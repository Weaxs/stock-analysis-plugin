import assert from "node:assert/strict";
import { randomUUID } from "node:crypto";
import { utimesSync, statSync, copyFileSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { resolvePython } from "../scripts/venv-python.mjs";
import { cliJson, failureMessage } from "../scripts/cli-json.mjs";
import { EventEmitter } from "node:events";
import { Readable } from "node:stream";
import { execFileSync, spawn } from "node:child_process";
import type { IncomingMessage, ServerResponse } from "node:http";
import {
  createDashboardHandler,
  dashboardQuoteSymbol,
  installedPlugin,
  isNewerVersion,
  normalizeWatchlist,
  readWatchlist,
  updateWatchlist,
  symbolRegion,
  writeWatchlist,
  type RunPy,
} from "../dsh/dashboard.js";

const here = dirname(fileURLToPath(import.meta.url));
const repoRoot = join(here, "..");
const sourceWeb = join(repoRoot, "dashboard", "web");
const temp = mkdtempSync(join(tmpdir(), "stock-dashboard-test-"));
// The handler serves built assets; tests stay build-free with a stand-in for the compiled app.js.
const webDir = join(temp, "web");
mkdirSync(webDir);
for (const file of ["index.html", "style.css"]) copyFileSync(join(sourceWeb, file), join(webDir, file));
writeFileSync(join(webDir, "app.js"), "/* compiled from app.ts */\n");
const realNow = Date.now;
let now = realNow();
Date.now = () => now;
const MINUTE = 60_000;

function mockResponse() {
  let status = 0;
  let headers: Record<string, unknown> = {};
  let body = "";
  const res = Object.assign(new EventEmitter(), {
    writeHead(code: number, value?: Record<string, unknown>) {
      status = code;
      headers = value ?? {};
      return this;
    },
    end(chunk?: unknown) {
      if (chunk !== undefined) body += String(chunk);
      return this;
    },
  }) as ServerResponse;
  return { res, status: () => status, headers: () => headers, body: () => body, json: () => JSON.parse(body) };
}

function get(url: string) {
  return { method: "GET", url, headers: { host: "127.0.0.1" } } as IncomingMessage;
}

function post(url: string, value: unknown, origin = "http://127.0.0.1") {
  const req = Readable.from([Buffer.from(JSON.stringify(value))]) as IncomingMessage;
  req.method = "POST";
  req.url = url;
  req.headers = { host: "127.0.0.1", origin, "content-type": "application/json" };
  return req;
}

async function call(handler: (req: IncomingMessage, res: ServerResponse) => Promise<void>, req: IncomingMessage) {
  const out = mockResponse();
  await handler(req, out.res);
  return out;
}

/** Deterministic Python stand-in that records every call and the peak concurrency. */
function fakePython(options: { phase?: string; fail?: (script: string, args: string[]) => boolean } = {}) {
  const calls: string[] = [];
  const timeouts = new Map<string, number | undefined>();
  let active = 0;
  let maxActive = 0;
  const runPy: RunPy = async (script, args, timeoutMs) => {
    const key = `${script}:${args.join(" ")}`;
    calls.push(key);
    timeouts.set(key, timeoutMs);
    active++;
    maxActive = Math.max(maxActive, active);
    await new Promise(resolve => setTimeout(resolve, 2));
    active--;
    if (options.fail?.(script, args)) throw new Error("secret stderr\n  at /private/provider.py");
    if (args[0] === "quotes") {
      return JSON.stringify(args[1].split(",").map(symbol => {
        if (options.fail?.(script, ["quote", symbol])) return { error: "secret stderr at /private/provider.py" };
        if (symbol === "018147") return { symbol, asset_type: "open_end_fund", nav: 1.716, trend: [{ date: "2026-11-18", close: 1.716 }] };
        if (symbol.startsWith("TIAA")) return { symbol, asset_type: "investment_advisory_portfolio", name: "长钱账户" };
        return { symbol, name: `Name ${symbol}`, price: 100, change_pct: 1.2, high: 101, low: 99 };
      }));
    }
    if (args[0] === "klines") {
      return JSON.stringify(args[1].split(",").map(symbol => options.fail?.(script, ["kline", symbol])
        ? { error: "secret stderr at /private/provider.py" }
        : [{ date: "2026-01-01", close: 10, open: 9 }, { date: "2026-01-02", close: 11 }, { date: "2026-01-03", close: "bad" }]));
    }
    if (script === "trading_calendar.py") {
      if (args[0] === "phases") {
        return JSON.stringify(Object.fromEntries(
          args[1].split(",").map(market => [market, { market, phase: options.phase ?? "post_market", phase_label: "盘后" }]),
        ));
      }
      return JSON.stringify({ market: args[1], phase: options.phase ?? "post_market", phase_label: "盘后" });
    }
    if (args[0] === "quote") return JSON.stringify({ symbol: args[1], name: `Name ${args[1]}`, price: 100, change_pct: 1.2, high: 101, low: 99 });
    if (args[0] === "market_indices") return JSON.stringify([{ code: "^HSI", name: "恒生指数", price: 20000, change_pct: -0.5 }]);
    if (args[0] === "sector_rankings") return JSON.stringify({ top: [{ name: "元件", change_pct: 5 }], bottom: [{ name: "白酒", change_pct: -3 }] });
    if (args[0] === "market_stats") return JSON.stringify({ up_count: 2, down_count: 1, flat_count: 1 });
    throw new Error(`unexpected call: ${key}`);
  };
  return { runPy, calls, timeouts, maxActive: () => maxActive };
}

/** How many batched `command` processes asked for `symbol`. */
function quoted(calls: string[], symbol: string, command = "quotes"): number {
  const prefix = `stock_data.py:${command} `;
  return calls.filter(call => call.startsWith(prefix) && call.slice(prefix.length).split(" ")[0].split(",").includes(symbol)).length;
}

try {
  // ---------- watchlist storage ----------
  const identity = JSON.parse(readFileSync(join(here, "fixtures/instrument_identity.json"), "utf8"));
  for (const { input, symbols } of identity.valid) assert.deepEqual(normalizeWatchlist(input), symbols);
  for (const symbol of identity.invalid) assert.throws(() => normalizeWatchlist([symbol]), /代码/);
  assert.throws(() => normalizeWatchlist("AAPL"), /数组/);
  assert.throws(() => normalizeWatchlist(["AAPL;rm"]), /代码/);
  assert.throws(() => normalizeWatchlist(Array.from({ length: 31 }, (_, i) => `S${i}`)), /30/);
  assert.equal(dashboardQuoteSymbol("002444"), "sz002444");
  assert.equal(dashboardQuoteSymbol("520500"), "sh520500");
  assert.equal(dashboardQuoteSymbol("920001"), "bj920001");
  assert.equal(dashboardQuoteSymbol("sh600519"), "sh600519");
  assert.equal(dashboardQuoteSymbol("AAPL"), "AAPL");
  assert.deepEqual(
    ["600519", "sh000001", "00700.HK", "7203.T", "005930.KS", "035720.KQ", "2330.TW", "AAPL", "BRK-B"].map(symbolRegion),
    ["cn", "cn", "hk", "jp", "kr", "kr", "tw", "us", "us"],
  );

  const watchlistFile = join(temp, "nested", "watchlist.json");
  writeWatchlist(watchlistFile, ["aapl", "00700.hk"]);
  assert.deepEqual(readWatchlist(watchlistFile), ["AAPL", "00700.HK"]);
  const parityFile = join(temp, "parity", "watchlist.json");
  mkdirSync(dirname(parityFile), { recursive: true });
  writeFileSync(parityFile, JSON.stringify({ symbols: ["600519", "sh600519", "000700.hk", "700.hk", "00700.HK", "0700.HK", "10700.HK"] }), "utf8");
  const readPythonWatchlist = () => JSON.parse(execFileSync(resolvePython(repoRoot), [join(repoRoot, "tools", "watchlist.py"), "list"], {
    encoding: "utf8",
    env: { ...process.env, STOCK_WATCHLIST_FILE: parityFile },
  }));
  const pythonWatchlist = readPythonWatchlist();
  assert.deepEqual(pythonWatchlist.symbols, readWatchlist(parityFile), "Python and dashboard preserve the same first spelling");
  assert.deepEqual(pythonWatchlist.symbols, ["600519", "000700.HK", "10700.HK"]);
  assert.deepEqual(await updateWatchlist(parityFile, "remove", ["00700.HK"]), ["600519", "10700.HK"]);
  assert.deepEqual(await updateWatchlist(parityFile, "add", ["399006", "sz399006"]), ["600519", "10700.HK", "399006", "sz399006"]);
  // Legacy readers ignore version and require symbols. Never expose a lossy v1 projection.
  const stored = () => JSON.parse(readFileSync(parityFile, "utf8"));
  assert.deepEqual(stored(), { version: 2, instruments: ["600519", "10700.HK", "399006", "sz399006"] });
  assert.deepEqual(readPythonWatchlist().symbols, readWatchlist(parityFile));
  assert.throws(() => normalizeWatchlist(stored().symbols), /数组/);
  await updateWatchlist(parityFile, "add", ["sz399001", "399001"]);
  await updateWatchlist(parityFile, "remove", ["399006"]);
  assert.equal(stored().version, 2, "another pair still needs protection");
  const remaining = await updateWatchlist(parityFile, "remove", ["sz399001"]);
  assert.deepEqual(remaining, ["600519", "10700.HK", "sz399006", "399001"]);
  assert.deepEqual(stored(), { version: 1, symbols: remaining });
  assert.deepEqual(readPythonWatchlist().symbols, remaining);
  writeFileSync(parityFile, JSON.stringify({ version: 2, instruments: null }));
  assert.throws(() => readWatchlist(parityFile), /instruments/);
  for (const payload of [
    { version: 3, symbols: ["AAPL"] },
    { version: 2, symbols: ["AAPL"] },
    { version: 2, symbols: ["AAPL"], instruments: ["MSFT"] },
    { version: 1, symbols: ["AAPL"], instruments: ["MSFT"] },
  ]) {
    const raw = JSON.stringify(payload);
    writeFileSync(parityFile, raw);
    await assert.rejects(updateWatchlist(parityFile, "add", ["NVDA"]));
    assert.equal(readFileSync(parityFile, "utf8"), raw);
  }
  const oversized = JSON.stringify({ symbols: Array.from({ length: 31 }, (_, i) => `S${i}`) });
  writeFileSync(parityFile, oversized);
  assert.throws(() => readWatchlist(parityFile), /最多保存 30/);
  assert.throws(() => writeWatchlist(parityFile, ["AAPL"]), /最多保存 30/);
  assert.equal(readFileSync(parityFile, "utf8"), oversized);
  writeFileSync(watchlistFile, "{broken", "utf8");
  assert.throws(() => readWatchlist(watchlistFile), /损坏/);
  {
    const handler = createDashboardHandler({ runPy: async () => "{}", watchlistFile, webDir });
    const out = await call(handler, post("/stock-analysis/api/watchlist", { op: "add", symbols: ["AAPL"] }));
    assert.equal(out.status(), 500);
    assert.equal(readFileSync(watchlistFile, "utf8"), "{broken", "failed POST must preserve the original bytes");
    const snap = await call(handler, get("/stock-analysis/api/snapshot"));
    assert.equal(snap.status(), 500, "a corrupt watchlist is reported, never treated as empty");
  }

  {
    const file = join(temp, "locked.json");
    writeWatchlist(file, ["AAPL"]);
    const lock = file + ".lock";
    mkdirSync(join(lock, `${process.pid}-${randomUUID()}`), { recursive: true });
    utimesSync(lock, 1, 1);
    const handler = createDashboardHandler({ runPy: async () => "{}", watchlistFile: file, webDir });
    const pending = handler.api("/api/watchlist", "POST", new URLSearchParams(),
      async () => JSON.stringify({ op: "remove", symbols: ["AAPL"] }));
    await new Promise(resolve => setTimeout(resolve, 5));
    handler.dispose();
    assert(statSync(lock).isDirectory(), "age alone never permits stealing another writer's lock");
    rmSync(lock, { recursive: true });
    assert.equal((await pending).status, 499);
    assert.deepEqual(readWatchlist(file), ["AAPL"], "a disposed dashboard cannot commit a waiting edit");
  }

  // A burst of slow financial requests must still leave room to refresh quotes.
  {
    const file = join(temp, "refresh-under-load.json");
    writeWatchlist(file, ["AAPL"]);
    const py = fakePython();
    let started = 0;
    const dashboard = createDashboardHandler({
      webDir, watchlistFile: file,
      runPy: async (script, args, timeout, signal) => {
        if (args[0] !== "valuation_history") return py.runPy(script, args, timeout, signal);
        started++;
        return new Promise<string>((_, reject) => signal?.addEventListener("abort", () => reject(new Error("aborted"))));
      },
    });
    const clients = Array.from({ length: 6 }, () => new AbortController());
    const requests = clients.map(client => dashboard.api("/api/fundamentals", "GET",
      new URLSearchParams("symbol=AAPL&view=valuation"), async () => "", client.signal));
    try {
      assert.equal(started, 4, "all slots available without a waiting refresh");
      const refresh = dashboard.tick();
      clients[0].abort();
      await requests[0];
      await new Promise(resolve => setImmediate(resolve));
      assert.equal(started, 4, "next vacancy goes to the waiting refresh");
      assert.ok(py.calls.length);
      await refresh;
      assert.equal(quoted(py.calls, "AAPL"), 1);
    } finally {
      dashboard.dispose();
      await Promise.all(requests);
    }
  }

  // Bare six-digit codes may turn out to be open-end funds after the first quote.
  {
    const file = join(temp, "instrument-type.json");
    writeWatchlist(file, ["018147", "600519", "000002", "AAPL", "520500", "sz159915"]);
    const py = fakePython({ fail: (_script, args) => args[0] === "quote" && args[1] === "000002" });
    let calls = 0;
    const dashboard = createDashboardHandler({
      webDir, watchlistFile: file,
      runPy: async (script, args) => {
        if (script === "name_resolver.py") return "[]";
        if (script !== "stateless_analysis.py") return py.runPy(script, args);
        calls++;
        return readFileSync(args[2], "utf8");
      },
    });
    const research = (symbol: string, view = "quality", data = {}) => dashboard.api("/api/research", "POST",
      new URLSearchParams({symbol, view}), async () => JSON.stringify(data));
    const peers = (symbol: string) => research("AAPL", "peers", { companies: [{symbol:"AAPL"}, {symbol}] });
    const sector = () => dashboard.api("/api/fundamentals", "GET", new URLSearchParams("symbol=018147&view=sector"), async () => "");
    try {
      for (const symbol of ["520500", "sz159915"]) {
        const result = await dashboard.api("/api/fundamentals", "GET", new URLSearchParams({ symbol, view: "financials" }), async () => "");
        assert.equal(result.status, 400, "ETF financials are unavailable even before the first quote");
        assert.equal((await peers(symbol)).status, 400);
      }
      assert.equal((await research("018147")).status, 409, "cannot dispatch a fund as a stock on cold start");
      assert.equal((await sector()).status, 409);
      assert.equal((await peers("018147")).status, 409);
      const refresh = dashboard.tick();
      assert.equal((await research("600519")).status, 409, "waiting on first quote");
      await refresh;
      assert.equal((await research("520500")).status, 400);
      assert.equal((await research("018147")).status, 400);
      assert.equal((await sector()).status, 400);
      assert.equal((await peers("018147")).status, 400);
      assert.equal((await research("000002")).status, 409, "a quote failure is not evidence of an exchange listing");
      assert.equal(calls, 0);
      assert.equal((await research("600519")).status, 200);
      assert.equal((await peers("600519")).status, 200);
      assert.equal(calls, 2);
    } finally { dashboard.dispose(); }
  }

  // Exact listing evidence can outlive a quote outage. A partial search result cannot.
  {
    const file = join(temp, "listing-evidence.json");
    writeWatchlist(file, ["600519", "018147"]);
    const py = fakePython({ fail: (_, args) => args[0] === "quote" || args[0] === "kline" });
    const calls: string[] = [];
    let lookups = 0;
    const dashboard = createDashboardHandler({
      webDir, watchlistFile: file,
      runPy: async (script, args) => {
        if (script === "name_resolver.py") {
          if (args[1] === "600519" && ++lookups > 1) return '{"error":"directory unavailable"}';
          return '[{"code":"600519","name":"贵州茅台"}]';
        }
        if (args[0] === "announcements") {
          calls.push(args[1]);
          return '{"announcements":[{"date":"2026-04-17","title":"年报"}]}';
        }
        if (args[0] === "desktop") {
          calls.push(JSON.parse(readFileSync(args[2], "utf8")).symbol);
          return "{}";
        }
        return py.runPy(script, args);
      },
    });
    const notices = (symbol: string) => dashboard.api("/api/fundamentals", "GET",
      new URLSearchParams({ symbol, view: "notices" }), async () => "");
    try {
      assert.equal((await notices("600519")).status, 200, "cold start can still retrieve filings without prices");
      await dashboard.tick();
      assert.equal((await notices("600519")).status, 200);
      assert.equal((await notices("018147")).status, 409);
      const query = new URLSearchParams("symbol=600519&view=quality");
      assert.equal((await dashboard.api("/api/research", "POST", query, async () => "{}")).status, 200);
      assert.equal(lookups, 1, "reuse a verified listing across tabs during the outage");
      assert.deepEqual(calls, ["600519", "600519", "600519"]);
      now += 31 * MINUTE;
      assert.equal((await notices("600519")).status, 409, "an expired match is not evidence when the directory fails");
    } finally { dashboard.dispose(); }
  }

  // A late NAV classification takes precedence over an earlier directory match.
  for (const view of ["peers", "quality", "notices"]) {
    const file = join(temp, "late-fund.json");
    writeWatchlist(file, ["018147", "600519"]);
    const py = fakePython();
    let release!: () => void, started!: () => void, peerCalls = 0;
    const blocked = new Promise<void>(resolve => { release = resolve; });
    const busy = new Promise<void>(resolve => { started = resolve; });
    const dashboard = createDashboardHandler({
      webDir, watchlistFile: file,
      runPy: async (script, args) => {
        if (script === "name_resolver.py") {
          if (args[1] === "600519") { started(); await blocked; }
          return JSON.stringify([{ code: args[1] }]);
        }
        if (args[0] === "peers") { peerCalls++; return "{}"; }
        if (args[0] === "desktop" || args[0] === "announcements") {
          started();
          await blocked;
          return '{"announcements":[]}';
        }
        return py.runPy(script, args);
      },
    });
    try {
      const data = view === "peers" ? { companies: [{ symbol: "018147" }, { symbol: "600519" }] } : {};
      const query = new URLSearchParams({ symbol: "018147", view });
      const response = view === "notices"
        ? dashboard.api("/api/fundamentals", "GET", query, async () => "")
        : dashboard.api("/api/research", "POST", query, async () => JSON.stringify(data));
      await busy;
      await dashboard.tick();
      release();
      assert.equal((await response).status, 400, "never return a stock report for a newly recognized fund");
      assert.equal(peerCalls, 0, "check all selected symbols before starting the peer calculation");
    } finally { release(); dashboard.dispose(); }
  }

  // Some executors finish terminating the child well after receiving the cancellation.
  {
    const file = join(temp, "research-shutdown.json");
    writeWatchlist(file, ["AAPL", "600519"]);
    let started = 0, close!: () => void, ready!: () => void;
    const closed = new Promise<void>(resolve => { close = resolve; });
    const busy = new Promise<void>(resolve => { ready = resolve; });
    const dashboard = createDashboardHandler({
      webDir, watchlistFile: file,
      runPy: async script => {
        if (++started === 2) ready();
        if (started <= 2) await closed;
        return script === "name_resolver.py" ? '[{"code":"600519"}]' : "{}";
      },
    });
    const read = (symbol: string, signal?: AbortSignal) => dashboard.api("/api/research", "POST",
      new URLSearchParams({ symbol, view: "quality" }), async () => "{}", signal);
    try {
      const controller = new AbortController();
      const responses: number[] = [];
      const first = ["AAPL", "600519"].map(s => read(s, controller.signal).then(r => responses.push(r.status)));
      await busy;
      controller.abort();
      await new Promise(resolve => setImmediate(resolve));
      assert.deepEqual(responses, [499, 499], "both report and listing callers can stop waiting before close");
      await Promise.all(first);
      const next = read("600519");
      await new Promise(resolve => setImmediate(resolve));
      assert.equal(started, 2, "children still closing must retain their Python slots");
      close();
      assert.equal((await next).status, 200);
      assert.equal(started, 4, "the next listing lookup and its report ran");
    } finally { close(); dashboard.dispose(); }
  }

  // A slow market must not hold up the other two markets or short queries, even during research.
  {
    const file = join(temp, "research-under-load.json");
    const symbols = ["AAPL", "MSFT", "GOOG", "AMD", "00700.HK", "600519"];
    writeWatchlist(file, symbols);
    const py = fakePython({ phase: "intraday" });
    const quoteBatches = new Map<string, number>();
    let releaseQuote!: () => void;
    const heldQuote = new Promise<void>(resolve => { releaseQuote = resolve; });
    let started = 0;
    let valuationStarted = false;
    let markBusy!: () => void;
    const busy = new Promise<void>(resolve => { markBusy = resolve; });
    const dashboard = createDashboardHandler({
      webDir, watchlistFile: file,
      runPy: async (script, args, timeout, signal) => {
        if (args[0] === "valuation_history") {
          valuationStarted = true;
          return '{"metrics":{"pb":{"current":3}}}';
        }
        if (args[0] === "quotes") {
          const batch = args[1].split(",");
          const count = 1 + (quoteBatches.get(batch[0]) ?? 0);
          quoteBatches.set(batch[0], count);
          if (count === 2) await heldQuote;
          return JSON.stringify(batch.map(symbol => ({ symbol, price: 99 + count })));
        }
        if (args[0] !== "desktop") return py.runPy(script, args, timeout, signal);
        signal?.throwIfAborted();
        if (++started === 2) markBusy();
        return new Promise<string>((_, reject) => signal?.addEventListener("abort", () => reject(new Error("aborted"))));
      },
    });
    const snapshot = async () => (await call(dashboard, get("/stock-analysis/api/snapshot"))).json();
    await dashboard.tick();
    assert.equal((await snapshot()).watchlist[0].quote.price, 100);
    const requests = symbols.map(symbol => dashboard.api("/api/research", "POST",
      new URLSearchParams({ symbol, view: "quality" }), async () => "{}"));
    try {
      await Promise.resolve(); // Accept the POST bodies before any filesystem callback can run.
      const preparing = (await snapshot()).pending;
      await busy;
      assert.equal(preparing, requests.length, "count both queued and writing inputs");
      assert.equal((await snapshot()).pending, requests.length, "Python and its input are one job");
      now += 31_000;
      const refresh = dashboard.tick();
      assert.deepEqual(["AAPL", "00700.HK", "600519"].map(s => quoteBatches.get(s)), [2, 2, 2],
        "all three regional batches must reach Python before any research or other quote returns");
      const pending = (await snapshot()).watchlist[0];
      assert.equal(pending.quote.price, 100);
      assert.equal(pending.quoteLoading, true);
      const valuation = dashboard.api("/api/fundamentals", "GET", new URLSearchParams("symbol=AAPL&view=valuation"), async () => "");
      assert(valuationStarted, "a short request must reach Python before any provider returns");
      assert.equal((await valuation).status, 200);
      releaseQuote();
      await refresh;
      const current = (await snapshot()).watchlist[0];
      assert.equal(current.quote.price, 101);
      assert.equal(current.quoteLoading, false);
      assert.equal(started, 2);
    } finally {
      releaseQuote();
      dashboard.dispose();
      const results = await Promise.all(requests);
      assert(results.every(r => r.status === 499));
      assert.equal(started, 2, "queued research must not start after cancellation");
    }
    assert.equal((await snapshot()).pending, 0, "cancelled input work cannot keep polling busy");
  }

  // Hold every background worker until disposal. A user request must still start.
  {
    const file = join(temp, "busy.json");
    writeWatchlist(file, ["AAPL"]);
    let blocked = 0;
    const calendarSignals: AbortSignal[] = [];
    const dashboard = createDashboardHandler({
      webDir, watchlistFile: file,
      runPy: async (_script, args, _timeout, signal) => {
        if (args[0] === "valuation_history") return '{"metrics":{"pb":{"current":3}}}';
        if (args[0] === "dividends" || args[0] === "earnings_calendar") calendarSignals.push(signal!);
        else blocked++;
        return new Promise<string>((_, reject) => signal?.addEventListener("abort", () => reject(new Error("aborted"))));
      },
    });
    try {
      await call(dashboard, get("/stock-analysis/api/snapshot?region=cn"));
      const client = mockResponse();
      const calendar = dashboard(get("/stock-analysis/api/fundamentals?symbol=AAPL&view=calendar"), client.res);
      await new Promise(resolve => setImmediate(resolve));
      assert.equal(calendarSignals.length, 1);
      client.res.emit("close");
      assert(calendarSignals[0].aborted, "disconnect cancels running calendar request");
      await calendar;
      assert.equal(calendarSignals.length, 1, "cancelled queued requests must never reach Python");
      const controller = new AbortController();
      const pending = dashboard.api("/api/fundamentals", "GET", new URLSearchParams("symbol=AAPL&view=valuation"),
        async () => "", controller.signal);
      await new Promise(resolve => setImmediate(resolve));
      controller.abort();
      const response = await pending;
      assert.equal(response.status, 200);
      assert.equal(blocked, 3);
    } finally {
      dashboard.dispose();
    }
  }

  // ---------- snapshot is served from memory and never waits for Python ----------
  {
    const file = join(temp, "never", "watchlist.json");
    writeWatchlist(file, ["002444"]);
    let started = 0;
    const signals: (AbortSignal | undefined)[] = [];
    const hang: RunPy = (_script, _args, _timeoutMs, signal) => {
      started++;
      signals.push(signal);
      return new Promise<string>((_resolve, reject) => signal?.addEventListener("abort", () => reject(new Error("aborted"))));
    };
    const handler = createDashboardHandler({ runPy: hang, watchlistFile: file, webDir });
    let done = false;
    const pending = call(handler, get("/stock-analysis/api/snapshot?region=cn")).then(out => { done = true; return out; });
    await new Promise(resolve => setTimeout(resolve, 20));
    assert(done, "snapshot must answer while every provider hangs");
    const snap = (await pending).json();
    assert.deepEqual(snap.watchlist.map((item: { symbol: string }) => item.symbol), ["002444"]);
    assert.equal(snap.watchlist[0].quote, null);
    assert.equal(snap.watchlist[0].quoteLoading, true);
    assert(snap.pending > 0, "the snapshot reports queued background work");
    handler.dispose();
    await new Promise(resolve => setTimeout(resolve, 5));
    const afterDispose = started;
    await handler.tick();
    assert.equal(started, afterDispose, "a disposed dashboard starts no new Python work");
    const after = (await call(handler, get("/stock-analysis/api/snapshot?region=cn"))).json();
    assert(signals.length > 0 && signals.every(signal => signal?.aborted), "dispose aborts running Python children");
    assert.equal(after.pending, 0, "dispose settles queued and running jobs");
  }

  // ---------- plugin version + update hint ----------
  {
    assert(isNewerVersion("0.2.12", "0.2.11"));
    assert(isNewerVersion("1.0.0", "0.9.99"));
    assert(!isNewerVersion("0.2.11", "0.2.11"));
    assert(!isNewerVersion("0.2.10", "0.2.11"));
    assert(!isNewerVersion("0.3.0-rc.1", "0.2.11"), "prereleases are not offered as updates");
    const versionFile = join(temp, "version", "watchlist.json");
    writeWatchlist(versionFile, []);
    const knownUpdates: Array<string | null> = [];
    const plugin = {
      name: "dsh-stock-analysis",
      version: "0.2.11",
      latest: async (knownUpdate: string | null) => {
        knownUpdates.push(knownUpdate);
        if (knownUpdates.length === 3) return null;
        return knownUpdates.length < 3 ? "0.2.12" : "0.2.13";
      },
    };
    const versioned = createDashboardHandler({ runPy: async () => "{}", watchlistFile: versionFile, webDir, plugin });
    const snapshotVersion = async () => (await call(versioned, get("/stock-analysis/api/snapshot"))).json().plugin;
    assert.deepEqual(await snapshotVersion(), { name: "dsh-stock-analysis", version: "0.2.11", latest: null });
    assert.equal((await snapshotVersion()).latest, "0.2.12");
    now += 60 * MINUTE - 1;
    await snapshotVersion();
    assert.equal(knownUpdates.length, 1, "reuse a successful check for one hour");
    now++;
    await Promise.all([snapshotVersion(), snapshotVersion()]);
    assert.equal(knownUpdates.length, 2, "overlapping polls share the version check after expiry");
    await call(versioned, post("/stock-analysis/api/refresh", {}));
    assert.equal(knownUpdates.length, 3, "manual refresh checks even with a fresh cached result");
    now += 29_999;
    assert.equal((await snapshotVersion()).latest, "0.2.12", "keep the last result when the registry fails");
    assert.equal(knownUpdates.length, 3, "wait 30 seconds before retrying");
    now++;
    await snapshotVersion();
    assert.equal((await snapshotVersion()).latest, "0.2.13");
    assert.deepEqual(knownUpdates, [null, "0.2.12", "0.2.12", "0.2.12"]);
    versioned.dispose();
    const unversioned = createDashboardHandler({ runPy: async () => "{}", watchlistFile: versionFile, webDir });
    assert.equal((await call(unversioned, get("/stock-analysis/api/snapshot"))).json().plugin, null);
    unversioned.dispose();
    const dshPkg = JSON.parse(readFileSync(join(repoRoot, "dsh", "package.json"), "utf8"));
    for (const dir of [join(repoRoot, "dsh"), join(repoRoot, "dsh", "dist")]) {
      const found = installedPlugin(dir);
      assert.deepEqual([found?.name, found?.version], [dshPkg.name, dshPkg.version], `${dir} resolves the dsh package.json`);
      assert.equal(found?.latest, undefined, "a checkout never offers a registry update");
    }
    for (const name of ["dsh-stock-analysis", "@weaxs/dsh-stock-analysis"]) {
      const installed = join(temp, "node_modules", name);
      mkdirSync(join(installed, "dist"), { recursive: true });
      writeFileSync(join(installed, "package.json"), JSON.stringify({ name, version: "0.2.11" }));
      const found = installedPlugin(join(installed, "dist"));
      assert.equal(found?.name, name);
      assert.equal(typeof found?.latest, "function", `${name} registry installs check for updates`);
    }
    const realFetch = globalThis.fetch;
    const configuredRegistry = process.env.npm_config_registry;
    const registries: string[] = [];
    try {
      delete process.env.npm_config_registry;
      let official = Response.json({ version: "unknown" });
      let mirrorVersion = "0.2.13";
      globalThis.fetch = async input => {
        registries.push(String(input));
        return new URL(String(input)).hostname === "registry.npmjs.org"
          ? official.clone()
          : Response.json({ version: mirrorVersion });
      };
      const installed = installedPlugin(join(temp, "node_modules/@weaxs/dsh-stock-analysis/dist"));
      assert(installed?.latest);
      assert.equal(await installed.latest(null), "0.2.13");
      assert.deepEqual(registries, [
        "https://registry.npmjs.org/@weaxs%2fdsh-stock-analysis/latest",
        "https://registry.npmmirror.com/@weaxs%2fdsh-stock-analysis/latest",
      ]);
      official = new Response(null, { status: 503 });
      mirrorVersion = "0.2.11";
      assert.equal(await installed.latest(null), null, "a mirror at the installed version is inconclusive");
      mirrorVersion = "0.2.12";
      assert.equal(await installed.latest("0.2.13"), null, "a lagging mirror cannot replace a known update");
      mirrorVersion = "0.2.13";
      assert.equal(await installed.latest("0.2.13"), "0.2.13", "a mirror can confirm a known update");
      official = Response.json({ version: "0.2.11" });
      assert.equal(await installed.latest("0.2.13"), "0.2.11", "the primary registry can roll back latest");
      registries.length = 0;
      process.env.npm_config_registry = "https://registry.example/";
      assert.equal(await installed.latest(null), "0.2.13");
      assert.deepEqual(registries, ["https://registry.example/@weaxs%2fdsh-stock-analysis/latest"]);
    } finally {
      globalThis.fetch = realFetch;
      if (configuredRegistry === undefined) delete process.env.npm_config_registry;
      else process.env.npm_config_registry = configuredRegistry;
    }
    assert.equal(installedPlugin(join(temp, "nothing")), undefined);
  }

  {
    const file = join(temp, "non-stock", "watchlist.json");
    writeWatchlist(file, ["018147", "TIAA001001"]);
    const py = fakePython();
    const dashboard = createDashboardHandler({ runPy: py.runPy, watchlistFile: file, webDir });
    await dashboard.tick();
    const [fund, advisor] = (await call(dashboard, get("/stock-analysis/api/snapshot"))).json().watchlist;
    // Roam invokes the same operations after host admission, without a Node HTTP request.
    const read = (path: string) => dashboard.api(path, "GET", new URLSearchParams(), async () => "");
    const snapshot = await read("/api/snapshot");
    assert.equal(snapshot.status, 200);
    assert.deepEqual(JSON.parse(JSON.stringify(snapshot.value)).watchlist, [fund, advisor]);
    assert.equal((await read("/api/refresh")).status, 405);
    assert.equal((await read("/app.js")).status, 404);
    assert.equal(advisor.region, "advisor");
    assert.equal(advisor.quote.name, "长钱账户");
    assert.equal(advisor.trend, null);
    assert.equal(quoted(py.calls, "TIAA001001", "klines"), 0);
    assert.equal(fund.region, "fund");
    assert.equal(fund.quote.nav, 1.716);
    assert.deepEqual(fund.trend, [{ date: "2026-11-18", close: 1.716 }]);
    await call(dashboard, post("/stock-analysis/api/refresh", {}));
    await dashboard.settle();
    assert(quoted(py.calls, "018147", "klines") <= 1, "a recognized fund uses its NAV series on refresh");
    dashboard.dispose();
  }

  {
    const file = join(temp, "research.json");
    const symbols = ["sh600519", "AAPL", "MSFT", "AMD", "GOOG", "AMZN", "NVDA"];
    const mismatched = ["sz600519", "sh002594", "bj600519", "sh920001"];
    writeWatchlist(file, [...symbols, "000700.HK", "BRK.B", "BRK-B", "7203.T", "sh000300", "sz399006", "VOD.L", "sz002594", ...mismatched]);
    let timedOut = false;
    const dashboard = createDashboardHandler({
      webDir, watchlistFile: file,
      runPy: async (_script, args) => timedOut
        ? cliJson("", failureMessage({ killed: true }))
        : readFileSync(args[2], "utf8"),
    });
    const research = (symbol: string, view: string, params = {}) => dashboard.api("/api/research", "POST",
      new URLSearchParams({symbol, view}), async () => JSON.stringify(params));
    const timeout = AbortSignal.timeout;
    try {
      const quality = await research(symbols[0], "quality");
      const report = quality.value as { symbol: string };
      assert.equal(report.symbol, symbols[0], "subsequent requests must keep the watchlist spelling");
      assert.equal((await research(report.symbol, "dcf")).status, 200);
      const peers = (items: string[]) => research(report.symbol, "peers", { companies: items.map(symbol => ({ symbol })) });
      const hk = await research("700.HK", "valuation");
      assert.equal(hk.status, 200);
      assert.equal((hk.value as {symbol: string}).symbol, "00700.HK");
      for (const spelling of ["BRK.B","BRK-B"]) {
        const result = await research(spelling, "quality");
        assert.equal(result.status, 200);
        assert.equal((result.value as {symbol: string}).symbol, spelling);
        assert.equal((await peers([report.symbol, spelling])).status, 200);
      }
      assert.equal((await peers([" SH600519 ", "brk.b", " 700.hk "])).status, 200);
      assert.equal((await peers([report.symbol, "BRK-B", "BRK.B"])).status, 400);
      assert.equal((await peers([report.symbol, "000700.HK", "700.hk"])).status, 400);
      assert.equal((await call(dashboard, get("/stock-analysis/api/comparison?symbol=brk.b&symbol=aapl"))).status(), 409);
      assert.equal((await research("BRK-B", "peers", { companies: [{symbol: "BRK.B"}, {symbol: "AAPL"}] })).status, 200);
      assert.equal((await call(dashboard, get("/stock-analysis/api/comparison?symbol=BRK-B&symbol=AAPL"))).status(), 409);
      assert.equal((await call(dashboard, get("/stock-analysis/api/comparison?symbol=BRK-B&symbol=BRK.B"))).status(), 400);
      assert.equal((await research("sz002594", "events")).status, 200);
      for (const symbol of ["7203.T", "sh000300", "sz399006", "VOD.L", ...mismatched]) {
        assert.equal((await research(symbol, "quality")).status, 400);
        assert.equal((await peers([report.symbol, symbol])).status, 400);
      }
      assert.equal((await peers(symbols.slice(0,6))).status, 200);
      assert.equal((await peers(symbols)).status, 400);
      assert.equal((await peers([report.symbol, "UNWATCHED"])).status, 400);
      assert.equal((await peers([report.symbol, report.symbol])).status, 400);
      assert.equal((await research(report.symbol, "dcf", { mode: "sotp" })).status, 400);
      assert.equal((await research(report.symbol, "peers", {
        companies: symbols.slice(0, 2).map(symbol => ({ symbol })),
        listing_premium: { symbol: "X", reference: "Y" },
      })).status, 400);
      timedOut = true;
      for (const view of ["dcf", "events", "quality"]) {
        assert.equal((await research(report.symbol, view)).status, 504, "Python timeout is not invalid financial input");
      }
      timedOut = false;
      const req = new Readable({ read() {} }) as IncomingMessage;
      const sample = post("/stock-analysis/api/research?symbol=AAPL&view=quality", {});
      Object.assign(req, { method: sample.method, headers: sample.headers, url: sample.url });
      const deadline = new AbortController();
      AbortSignal.timeout = ms => ms === 42_000 ? deadline.signal : timeout(ms);
      const pending = call(dashboard, req);
      req.push(Buffer.from("{"));
      deadline.abort();
      const timer = setTimeout(() => req.push(null), 100);
      const response = await pending;
      clearTimeout(timer);
      assert.equal(response.status(), 504, "the request timeout includes incomplete JSON bodies");
      assert.equal(req.listenerCount("data"), 0);
      req.destroy();
    } finally {
      AbortSignal.timeout = timeout;
      dashboard.dispose();
    }
  }

  {
    const file = join(temp, "comparison.json");
    writeWatchlist(file, ["600519", "AAPL"]);
    const py = fakePython();
    const dashboard = createDashboardHandler({
      webDir, watchlistFile: file,
      runPy: async (script, args) => script === "stateless_analysis.py"
        ? execFileSync(resolvePython(repoRoot), [join(repoRoot, "tools", script), ...args], { encoding: "utf8" })
        : py.runPy(script, args),
    });
    try {
      const research = (symbol: string, view: string, params = {}) => dashboard.api("/api/research", "POST",
        new URLSearchParams({symbol, view}), async () => JSON.stringify(params));
      assert.equal((await research("MSFT", "quality")).status, 404);
      assert.equal((await research("AAPL", "unknown")).status, 400);
      const model = {currency:"USD", units:"million", base_revenue:100, diluted_shares:10, current_price:20, reverse:true,
        revenue_growth:[0.1], operating_margin:[0.2], tax_rate:[0.25], wacc:[0.1], terminal_wacc:0.08,
        terminal_growth:0.02, terminal_roic:0.1, sales_to_capital:2};
      const valuation = await research("AAPL", "dcf", model);
      assert.equal(valuation.status, 200);
      assert.equal((valuation.value as {sensitivity:unknown[]}).sensitivity.length, 9);
      assert.equal((await research("AAPL", "dcf", {...model, terminal_growth:0.09})).status, 422);
      const path = "/stock-analysis/api/comparison?symbol=AAPL&symbol=";
      assert.equal((await call(dashboard, get(path + "600519"))).status(), 409);
      await dashboard.tick();
      const calls = py.calls.length;
      assert.equal((await call(dashboard, get(path + "AAPL"))).status(), 400);
      assert.equal((await call(dashboard, get(path + "MSFT"))).status(), 400);
      const comparison = call(dashboard, get(path + "600519"));
      const pending = async () => (await call(dashboard, get("/stock-analysis/api/snapshot"))).json().pending;
      const preparing = await pending();
      const response = await comparison;
      assert.equal(preparing, 1, "the comparison input counts before Python starts");
      assert.equal(response.status(), 200);
      assert.deepEqual(response.json().dates, ["2026-01-01", "2026-01-02"]);
      assert.equal(response.json().series.AAPL[0], 100);
      assert.equal(response.json().correlations[0].samples, 1);
      assert.equal(response.json().correlations[0].correlation, null);
      assert.equal(await pending(), 0);
      assert.equal(calls, py.calls.length, "comparison should reuse cached prices");
    } finally {
      dashboard.dispose();
    }
  }

  // ---------- warm-up fetches the fixed job set within the worker budget ----------
  const file = join(temp, "api", "watchlist.json");
  writeWatchlist(file, ["600519", "AAPL", "00700.HK"]);
  const py = fakePython();
  const digestFile = join(temp, "digest.json");
  const event = { symbol: "AAPL", kind: "risk", summary: "新增应收风险", source: "季度报告", asOf: "2026-01-01T12:00:00Z" };
  writeFileSync(digestFile, JSON.stringify({ expiresAt: "2099-01-02T00:00:00Z", items: [
    { ...event, symbol: "aapl", privateNote: "hidden" }, { ...event, symbol: "SH600519" },
    { ...event, symbol: "700.hk" }, { ...event, symbol: "NVDA" },
  ] }));
  {
    const pairFile = join(temp, "pair.json");
    const summary = join(temp, "pair-digest.json");
    const dashboard = createDashboardHandler({ runPy: fakePython().runPy, watchlistFile: pairFile, webDir, digestFile: summary });
    const index = { ...event, symbol: "sz399006" };
    const alerts = [index, event];
    const read = async (payload: object) => {
      writeFileSync(summary, JSON.stringify({ expiresAt: "2099-01-02T00:00:00Z", ...payload }));
      return (await call(dashboard, get("/stock-analysis/api/snapshot?region=cn"))).json().digest;
    };
    writeWatchlist(pairFile, ["399006", "AAPL"]);
    const legacy = await read({ items: alerts });
    assert.match(legacy.warning, /重新生成/);
    assert.deepEqual(legacy.items, [event]);
    assert.deepEqual((await read({ identityVersion: 2, alerts })).items, [event]);
    await updateWatchlist(pairFile, "add", ["sz399006"]);
    assert.deepEqual((await read({ items: alerts })).items, [event]);
    assert.deepEqual((await read({ identityVersion: 2, alerts })).items, alerts);
    assert.deepEqual((await read({ identityVersion: 2, alerts, items: alerts })).items, []);
    assert.deepEqual((await read({ identityVersion: 3, items: alerts })).items, []);
    dashboard.dispose();
  }
  const handler = createDashboardHandler({ runPy: py.runPy, watchlistFile: file, webDir, digestFile });
  {
    await handler.tick();
    await handler.settle();
    assert(py.maxActive() <= 4, `python concurrency ${py.maxActive()} exceeded four`);
    const quoteBatches = py.calls.filter(call => call.startsWith("stock_data.py:quotes "));
    assert.equal(quoteBatches.length, 3, "one quote process per active watchlist region (cn, us, hk)");
    assert(quoteBatches.every(call => call.endsWith(" --watchlist")));
    const cnQuoteBatch = quoteBatches.find(call => call.includes("600519"));
    assert(cnQuoteBatch && cnQuoteBatch.includes("sh000001") && !cnQuoteBatch.includes("AAPL"), "CN stock and indices share one batch separate from overseas symbols");
    for (const symbol of ["600519", "AAPL", "00700.HK", "sh000001"]) assert.equal(quoted(py.calls, symbol), 1, `missing quote ${symbol}`);
    assert(quoteBatches.every(call => py.timeouts.get(call) === 40_000), "the batch outlives the CLI's own 30 s per-row deadline");
    for (const expected of [
      "stock_data.py:market_indices --region hk",
      "stock_data.py:sector_rankings --top 5 --direction both --board-type industry",
      "stock_data.py:market_stats --market A",
      "stock_data.py:market_stats --market HK",
      "stock_data.py:market_stats --market US",
      "trading_calendar.py:phase CN",
    ]) assert(py.calls.includes(expected), `missing ${expected}`);
    assert.equal(py.calls.filter(call => call.startsWith("trading_calendar.py:phase ")).length, 6, "each market phase runs in its own isolated process");
    assert(!py.calls.includes("stock_data.py:market_indices --region cn"), "A-share indices use direct quotes");
    assert.equal(py.timeouts.get("stock_data.py:market_stats --market US"), 60_000);
    const klines = py.calls.filter(call => call.startsWith("stock_data.py:klines "));
    assert.equal(klines.length, 6, "one trend process per region, so slow Yahoo regions cannot hold up A-share charts");
    for (const symbol of ["600519", "sh000001", "AAPL", "^IXIC", "00700.HK", "^HSI"]) assert.equal(quoted(py.calls, symbol, "klines"), 1, `missing trend ${symbol}`);
    assert(klines.every(call => call.endsWith(" --count 30") && py.timeouts.get(call) === 40_000), "trend batches outlive the CLI's 30 s per-row deadline");

    const out = await call(handler, get("/stock-analysis/api/snapshot?region=hk&script=evil.py&argv=bad"));
    assert.equal(out.status(), 200);
    assert.equal(out.headers()["cache-control"], "no-store");
    const snap = out.json();
    assert.deepEqual(snap.watchlist.map((item: { symbol: string; region: string }) => [item.symbol, item.region]), [["600519", "cn"], ["AAPL", "us"], ["00700.HK", "hk"]]);
    assert.equal(snap.digest.expiresAt, "2099-01-02T00:00:00Z");
    assert.deepEqual(snap.digest.items, [event, { ...event, symbol: "600519" }, { ...event, symbol: "00700.HK" }]);
    writeFileSync(digestFile, JSON.stringify({ expiresAt: "2000-01-02T00:00:00Z", items: [event] }));
    const expired = (await call(handler, get("/stock-analysis/api/snapshot?region=hk"))).json();
    assert.match(expired.digest.warning, /过期/);
    assert.deepEqual(expired.digest.items, []);
    writeFileSync(digestFile, "{broken");
    const broken = (await call(handler, get("/stock-analysis/api/snapshot?region=hk"))).json();
    assert.match(broken.digest.warning, /无法读取/);
    assert.equal(snap.watchlist[0].quote.symbol, "600519", "quotes keep the saved watchlist code");
    assert.deepEqual(snap.watchlist[0].trend, [{ date: "2026-01-01", close: 10 }, { date: "2026-01-02", close: 11 }], "trends are compact and drop invalid rows");
    assert.equal(snap.market.region, "hk");
    assert.deepEqual(snap.market.indices.map((row: { code: string }) => row.code), ["^HSI", "^HSCE", "^HSTECH"]);
    assert.equal(snap.market.indices[0].quote.price, 20000);
    assert.equal(snap.market.indices[1].quote, null, "missing provider rows stay empty rather than invented");
    assert.equal(snap.ribbon[0].code, "sh000001");
    assert.equal(snap.ribbon[0].quote.price, 100);
    assert.equal(snap.stats.cn.value.up_count, 2);
    assert.deepEqual(Object.keys(snap.stats), ["cn", "hk", "us"], "breadth covers A/HK/US only");
    assert.equal(snap.sectors.value.bottom[0].name, "白酒");
    assert.equal(snap.phases.cn.phase, "post_market");
    assert(!py.calls.some(call => /evil|bad/.test(call)), "query parameters cannot select commands");
  }

  // ---------- freshness follows trading phase and viewers ----------
  {
    const before = py.calls.length;
    await handler.tick();
    await handler.settle();
    assert.equal(py.calls.length, before, "fresh values are not refetched");

    now += 6 * MINUTE;
    await handler.tick();
    await handler.settle();
    const phaseOnly = py.calls.slice(before);
    assert(phaseOnly.length > 0 && phaseOnly.every(call => call.startsWith("trading_calendar.py")), "outside trading hours only the phase refreshes within 30 minutes");

    now += 30 * MINUTE;
    const mark = py.calls.length;
    await handler.tick();
    await handler.settle();
    assert.equal(quoted(py.calls.slice(mark), "600519"), 1, "closed-market quotes refresh every 30 minutes");
  }
  {
    const tradingFile = join(temp, "trading", "watchlist.json");
    writeWatchlist(tradingFile, ["600519"]);
    const trading = fakePython({ phase: "afternoon" });
    const live = createDashboardHandler({ runPy: trading.runPy, watchlistFile: tradingFile, webDir });
    await live.tick();
    await live.settle();
    const quoteCalls = () => quoted(trading.calls, "600519");
    now += 40_000;
    await live.tick();
    await live.settle();
    assert.equal(quoteCalls(), 1, "without a viewer, trading quotes wait five minutes");
    await call(live, get("/stock-analysis/api/snapshot"));
    await live.settle();
    assert.equal(quoteCalls(), 2, "an open page tightens trading quotes to 30 seconds");
    now += 5 * MINUTE;
    await live.tick();
    await live.settle();
    assert.equal(quoteCalls(), 3);
  }

  {
    const holidayFile = join(temp, "holiday", "watchlist.json");
    writeWatchlist(holidayFile, ["600519"]);
    const holiday = fakePython({ phase: "closed" });
    const idle = createDashboardHandler({ runPy: holiday.runPy, watchlistFile: holidayFile, webDir });
    await idle.tick();
    await idle.settle();
    const quoteCalls = () => quoted(holiday.calls, "600519");
    now += 61 * MINUTE;
    await idle.tick();
    await idle.settle();
    assert.equal(quoteCalls(), 1, "non-trading days do not refresh hourly");
    now += 60 * MINUTE;
    await idle.tick();
    await idle.settle();
    assert.equal(quoteCalls(), 2, "non-trading days refresh every two hours");
  }

  // ---------- failures keep the last value, are sanitized and back off ----------
  {
    const failFile = join(temp, "fail", "watchlist.json");
    writeWatchlist(failFile, ["AAPL"]);
    let failing = false;
    const flaky = fakePython({ fail: (_script, args) => failing && (args[0] === "phase" || ((args[0] === "quote" || args[0] === "kline") && args[1] === "AAPL")) });
    const failHandler = createDashboardHandler({ runPy: flaky.runPy, watchlistFile: failFile, webDir });
    await failHandler.tick();
    await failHandler.settle();
    failing = true;
    await call(failHandler, post("/stock-analysis/api/refresh", {}));
    await failHandler.settle();
    const snap = (await call(failHandler, get("/stock-analysis/api/snapshot"))).json();
    const item = snap.watchlist[0];
    assert.equal(snap.phases.us, null, "failed phase refresh must not drive market actions");
    assert.equal(item.quote.price, 100, "a failed refresh keeps the last good quote");
    assert.equal(item.quoteError, "报价暂不可用");
    assert.equal(item.trendError, "K线暂不可用", "a failed klines row fails only that trend");
    assert(item.trend.length > 0, "and keeps its last good trend");
    assert(snap.market.indices.every((row: { updatedAt?: string | null }) => typeof row.updatedAt === "string"), "index rows carry their update time");
    assert(!JSON.stringify(snap).includes("secret") && !JSON.stringify(snap).includes("/private"), "provider errors are sanitized");
    const attempts = () => quoted(flaky.calls, "AAPL");
    const afterFailure = attempts();
    now += 30_000;
    await failHandler.tick();
    await failHandler.settle();
    assert.equal(attempts(), afterFailure, "a failure is not retried within a minute");
    now += MINUTE;
    await failHandler.tick();
    await failHandler.settle();
    assert.equal(attempts(), afterFailure + 1, "the first retry happens after a minute");
    now += MINUTE + 1000;
    await failHandler.tick();
    await failHandler.settle();
    assert.equal(attempts(), afterFailure + 1, "repeated failures back off exponentially");
  }
  {
    const batchFile = join(temp, "batch-fail", "watchlist.json");
    writeWatchlist(batchFile, ["600519", "AAPL"]);
    const broken = fakePython({ fail: (_script, args) => args[0] === "quotes" });
    const batchHandler = createDashboardHandler({ runPy: broken.runPy, watchlistFile: batchFile, webDir });
    await batchHandler.tick();
    await batchHandler.settle();
    const snap = (await call(batchHandler, get("/stock-analysis/api/snapshot"))).json();
    assert.deepEqual(snap.watchlist.map((row: { quoteError: string }) => row.quoteError), ["数据暂不可用", "数据暂不可用"], "a failed batch fails each quote");
    assert.equal(snap.ribbon[0].error, "数据暂不可用");
    await batchHandler.dispose();
  }

  // ---------- manual refresh ----------
  {
    const mark = py.calls.length;
    const wrong = await call(handler, get("/stock-analysis/api/refresh"));
    assert.equal(wrong.status(), 405);
    const out = await call(handler, post("/stock-analysis/api/refresh", {}));
    assert.equal(out.status(), 202);
    await handler.settle();
    assert(quoted(py.calls.slice(mark), "AAPL") > 0, "refresh refetches fresh entries");
    const client = new AbortController();
    const comparison = handler.api("/api/comparison", "GET", new URLSearchParams("symbol=AAPL&symbol=600519"),
      async () => "", client.signal);
    const during = await call(handler, post("/stock-analysis/api/refresh", {}));
    client.abort();
    assert.equal((await comparison).status, 499);
    assert.equal(during.json().pending, out.json().pending + 1, "manual refresh includes the preparing comparison once");
    await handler.settle();
    const crossSite = await call(handler, post("/stock-analysis/api/refresh", {}, "https://evil.example"));
    assert.equal(crossSite.status(), 403);
  }

  // ---------- watchlist edits ----------
  {
    const out = await call(handler, post("/stock-analysis/api/watchlist", { op: "add", symbols: ["7203.T", "aapl"] }));
    assert.equal(out.status(), 200);
    assert.deepEqual(out.json().symbols, ["600519", "AAPL", "00700.HK", "7203.T"]);
    await handler.settle();
    assert(quoted(py.calls, "7203.T") > 0, "new symbols are fetched right away");
    const dup = await call(handler, post("/stock-analysis/api/watchlist", { op: "add", symbols: ["sh600519"] }));
    assert.deepEqual(dup.json().symbols, ["600519", "AAPL", "00700.HK", "7203.T"], "prefixed spelling of a saved A-share is not added twice");
    const removed = await call(handler, post("/stock-analysis/api/watchlist", { op: "remove", symbols: ["sh600519"] }));
    assert.deepEqual(removed.json().symbols, ["AAPL", "00700.HK", "7203.T"]);
    const listed = await call(handler, get("/stock-analysis/api/watchlist"));
    assert.deepEqual(listed.json().symbols, ["AAPL", "00700.HK", "7203.T"]);
    for (const body of [{ op: "add", symbols: ["BAD;CODE"] }, null, { op: "rename", symbols: ["AAPL"] }, { symbols: ["AAPL"] }]) {
      const bad = await call(handler, post("/stock-analysis/api/watchlist", body));
      assert.equal(bad.status(), 400);
    }
    assert.equal(readWatchlist(file).length, 3, "invalid writes cannot change state");

    const mergeFile = join(temp, "merge", "watchlist.json");
    writeWatchlist(mergeFile, ["600519"]);
    const merge = createDashboardHandler({ runPy: py.runPy, watchlistFile: mergeFile, webDir });
    await Promise.all([
      call(merge, post("/stock-analysis/api/watchlist", { op: "add", symbols: ["AAPL"] })),
      call(merge, post("/stock-analysis/api/watchlist", { op: "add", symbols: ["MSFT"] })),
    ]);
    assert.deepEqual(readWatchlist(mergeFile), ["600519", "AAPL", "MSFT"], "incremental adds cannot erase another tab's update");
    await merge.settle();

    const indexFile = join(temp, "index-watchlist", "watchlist.json");
    writeWatchlist(indexFile, ["sh000001"]);
    const indexPy = fakePython();
    const indexDashboard = createDashboardHandler({ runPy: indexPy.runPy, watchlistFile: indexFile, webDir });
    await indexDashboard.tick();
    await indexDashboard.settle();
    assert.equal(quoted(indexPy.calls, "sh000001"), 1);
    assert.equal(quoted(indexPy.calls, "sh000001", "klines"), 1);
    await indexDashboard.dispose();

    const crossFile = join(temp, "cross-process", "watchlist.json");
    writeWatchlist(crossFile, []);
    const moduleUrl = new URL("../dsh/dashboard.ts", import.meta.url).href;
    async function writer(prefix: string): Promise<void> {
      const source = `import { updateWatchlist } from ${JSON.stringify(moduleUrl)};
        const start = Date.now() + 200;
        while (Date.now() < start) await new Promise(resolve => setTimeout(resolve, 5));
        for (let i = 0; i < 10; i++) await updateWatchlist(process.env.WATCHLIST_TEST_FILE, "add", [process.env.WATCHLIST_PREFIX + i]);`;
      await new Promise<void>((resolve, reject) => {
        const child = spawn(process.execPath, ["--import", "tsx", "--input-type=module", "--eval", source], {
          env: { ...process.env, WATCHLIST_TEST_FILE: crossFile, WATCHLIST_PREFIX: prefix },
          stdio: ["ignore", "ignore", "pipe"],
        });
        let stderr = "";
        child.stderr.on("data", chunk => { stderr += String(chunk); });
        child.on("error", reject);
        child.on("exit", code => code === 0 ? resolve() : reject(new Error(stderr || `writer exited ${code}`)));
      });
    }
    // Windows reports a numeric status for self-termination. Use a distinct exit
    // code there so an unrelated child error cannot satisfy the crash check.
    const crashStatus = 86;
    const crash = `
      import fs from "node:fs";
      import { syncBuiltinESMExports } from "node:module";
      const read = fs.readFileSync;
      fs.readFileSync = (path, ...args) => {
        if (path === process.env.WATCHLIST_TEST_FILE) {
          if (process.platform === "win32") process.exit(${crashStatus});
          process.kill(process.pid, "SIGKILL");
        }
        return read(path, ...args);
      };
      syncBuiltinESMExports();
      const { updateWatchlist } = await import(${JSON.stringify(moduleUrl)});
      await updateWatchlist(process.env.WATCHLIST_TEST_FILE, "add", ["LOST"]);
    `;
    assert.throws(() => execFileSync(process.execPath, ["--import", "tsx", "--input-type=module", "--eval", crash], {
      env: { ...process.env, WATCHLIST_TEST_FILE: crossFile },
    }), process.platform === "win32" ? { status: crashStatus, signal: null } : { signal: "SIGKILL" });
    assert(statSync(crossFile + ".lock").isDirectory());
    const abandoned = crossFile + ".abandoned";
    mkdirSync(abandoned + ".lock");
    utimesSync(abandoned + ".lock", new Date(now), new Date(now));
    const waiting = new AbortController();
    const fresh = updateWatchlist(abandoned, "add", ["BLOCKED"], waiting.signal);
    waiting.abort();
    await assert.rejects(fresh, { name: "AbortError" });
    assert.deepEqual(readWatchlist(abandoned), []);
    utimesSync(abandoned + ".lock", 1, 1);
    assert.deepEqual(await updateWatchlist(abandoned, "add", ["AAPL"], AbortSignal.timeout(1000)), ["AAPL"]);
    // Windows can return EPERM after a competitor takes over the marker without removing the lock.
    const recoveryRace = `
      import assert from "node:assert/strict";
      import fs from "node:fs";
      import { basename, join } from "node:path";
      import { syncBuiltinESMExports } from "node:module";
      const file = process.env.WATCHLIST_TEST_FILE;
      const lock = file + ".lock";
      const [owner] = fs.readdirSync(process.env.CRASH_LOCK);
      const marker = join(lock, owner);
      fs.mkdirSync(marker, { recursive: true });
      const rename = fs.renameSync;
      const replacement = join(lock, process.pid + owner.slice(owner.indexOf("-")));
      let race = "none";
      fs.renameSync = (path, ...args) => {
        if (path !== marker) return rename(path, ...args);
        // Simulate two handles renaming the same dead marker. Neither rename
        // alone establishes exclusive ownership of the watchlist.
        if (race === "success") {
          rename(path, ...args);
          return rename(args[0], replacement);
        }
        if (race === "EPERM") rename(marker, replacement);
        throw Object.assign(new Error("marker busy"), { code: "EPERM" });
      };
      syncBuiltinESMExports();
      const { updateWatchlist } = await import(${JSON.stringify(moduleUrl)});
      await assert.rejects(updateWatchlist(file, "add", ["DENIED"]), { code: "EPERM" });
      for (race of ["EPERM", "success"]) {
        const controller = new AbortController();
        const pending = updateWatchlist(file, "add", ["MSFT"], controller.signal);
        controller.abort();
        await assert.rejects(pending, { name: "AbortError" });
        assert.deepEqual(fs.readdirSync(lock), [basename(replacement)]);
        assert.equal(fs.existsSync(file), false);
        rename(replacement, marker);
      }
    `;
    execFileSync(process.execPath, ["--import", "tsx", "--input-type=module", "--eval", recoveryRace], {
      env: { ...process.env, WATCHLIST_TEST_FILE: crossFile + ".race", CRASH_LOCK: crossFile + ".lock" },
    });
    await Promise.all([writer("A"), writer("B")]);
    assert.deepEqual(readWatchlist(crossFile).sort(), ["A", "B"].flatMap(prefix =>
      Array.from({ length: 10 }, (_, i) => prefix + i)), "two processes cannot erase each other's additions");
  }

  // ---------- request validation and same-origin guard ----------
  {
    const bad = await call(handler, get("/stock-analysis/api/snapshot?region=bad"));
    assert.equal(bad.status(), 400);
    assert.match(bad.json().error, /市场/);
    assert.equal((await call(handler, get("/stock-analysis/api/market?region=cn"))).status(), 404, "retired routes are gone");

    const evil = get("/stock-analysis/api/snapshot");
    evil.headers.host = "evil.example";
    evil.headers.origin = "https://evil.example";
    assert.equal((await call(handler, evil)).status(), 403, "an evil Host cannot pass the same-origin check");
    const crossSite = get("/stock-analysis/api/snapshot");
    crossSite.headers["sec-fetch-site"] = "cross-site";
    assert.equal((await call(handler, crossSite)).status(), 403);
    const ipv6 = get("/stock-analysis/api/snapshot");
    ipv6.headers.host = "[::1]:49488";
    assert.equal((await call(handler, ipv6)).status(), 200, "IPv6 loopback remains supported");
    const crossWrite = await call(handler, post("/stock-analysis/api/watchlist", { op: "add", symbols: ["MSFT"] }, "https://evil.example"));
    assert.equal(crossWrite.status(), 403);
    assert(!readWatchlist(file).includes("MSFT"), "cross-origin write cannot change state");
  }

  // ---------- static assets ----------
  {
    const page = await call(handler, get("/stock-analysis/"));
    assert.equal(page.status(), 200);
    assert.match(page.body(), /股票仪表盘/);
    assert.match(page.headers()["content-type"] as string, /text\/html/);
    assert(typeof page.headers().etag === "string", "static assets emit an ETag");
    const cachedReq = get("/stock-analysis/");
    cachedReq.headers["if-none-match"] = page.headers().etag as string;
    const notModified = await call(handler, cachedReq);
    assert.equal(notModified.status(), 304, "matching If-None-Match returns 304 without body");
    assert.equal(notModified.body(), "");
    assert.match(page.body(), /<script src="\.\/app\.js"/, "the page loads the compiled bundle");
    assert.match((await call(handler, get("/stock-analysis/app.js"))).headers()["content-type"] as string, /javascript/);
    for (const asset of ["app.js", "style.css"]) assert.equal((await call(handler, get(`/stock-analysis/${asset}`))).status(), 200);
    assert.equal((await call(handler, get("/stock-analysis/../package.json"))).status(), 404);
    const appSource = readFileSync(join(sourceWeb, "app.ts"), "utf8");
    assert(appSource.includes("./api/snapshot"), "the page reads one memory snapshot");
    assert(!/api\/(?:market|index-trend|watchlist\/quote)/.test(appSource), "the page does not call retired per-symbol routes");
  }
  await handler.settle();

  // ---------- name/pinyin fuzzy search endpoint ----------
  {
    const searchFile = join(temp, "search", "watchlist.json");
    writeWatchlist(searchFile, []);
    const searchHandler = createDashboardHandler({
      runPy: async (script, args) => {
        if (script === "name_resolver.py" && args[0] == "resolve") {
          return JSON.stringify([
            { code: "600519", name: "贵州茅台", score: 1.0 },
            { code: "00700.HK", name: "腾讯控股", score: 0.9 },
          ]);
        }
        return "{}";
      },
      watchlistFile: searchFile,
      webDir,
    });
    const emptyRes = await call(searchHandler, get("/stock-analysis/api/search?q="));
    assert.equal(emptyRes.status(), 200);
    assert.deepEqual(emptyRes.json().results, []);
    const hitRes = await call(searchHandler, get("/stock-analysis/api/search?q=%E8%8C%85%E5%8F%B0"));
    assert.equal(hitRes.status(), 200);
    assert.deepEqual(hitRes.json().results, [
      { symbol: "600519", name: "贵州茅台", region: "cn", score: 1 },
      { symbol: "00700.HK", name: "腾讯控股", region: "hk", score: 0.9 },
    ]);
    const tooLong = await call(searchHandler, get(`/stock-analysis/api/search?q=${"a".repeat(65)}`));
    assert.equal(tooLong.status(), 400);
    searchHandler.dispose();
  }

  // ---------- resident warmer lifecycle ----------
  {
    const warmFile = join(temp, "warm", "watchlist.json");
    writeWatchlist(warmFile, ["600519"]);
    const warm = fakePython();
    const resident = createDashboardHandler({ runPy: warm.runPy, watchlistFile: warmFile, webDir, warm: true });
    await new Promise(resolve => setTimeout(resolve, 5));
    assert(warm.calls.length > 0, "the warmer starts without waiting for a page");
    resident.dispose();
    await resident.settle();
  }

  // ---------- per-market phase isolation and priority scheduling ----------
  {
    const phaseFile = join(temp, "phase-isolated", "watchlist.json");
    writeWatchlist(phaseFile, ["600519"]);
    const py = fakePython({
      fail: (script, args) => script === "trading_calendar.py" && args[0] === "phase" && args[1] === "CN",
    });
    const isolated = createDashboardHandler({ runPy: py.runPy, watchlistFile: phaseFile, webDir });
    await isolated.tick();
    const snap = (await call(isolated, get("/stock-analysis/api/snapshot"))).json();
    assert.equal(snap.phases.cn, null, "failing CN phase stays isolated");
    assert.equal(snap.phases.us.phase, "post_market", "unaffected US phase still succeeds independently");
    assert.equal(snap.phases.hk.phase, "post_market", "unaffected HK phase still succeeds independently");
    assert(py.maxActive() <= 4, "preserves the 4-process worker limit");
    // Priority-0 phases (6) and priority-1 CN quotes must all start before priority-2 overseas indices.
    const firstQuoteIdx = py.calls.findIndex(c => c.startsWith("stock_data.py:quotes "));
    const firstIndexIdx = py.calls.findIndex(c => c.startsWith("stock_data.py:market_indices "));
    assert(firstQuoteIdx >= 0 && firstIndexIdx > firstQuoteIdx, `expected quotes (${firstQuoteIdx}) before indices (${firstIndexIdx})`);
    isolated.dispose();
  }

  // ---------- package manifest ----------
  const pkg = JSON.parse(readFileSync(join(repoRoot, "dsh", "package.json"), "utf8"));
  assert.equal(pkg.exports["./client"], "./dist/client.js");
  assert.equal(pkg.dsh.client.platform, "web");
  assert(pkg.dsh.client.inject.includes("@deepseek-ai/dsh-client-ui-sidebar"));
  assert(pkg.dsh.client.inject.includes("@deepseek-ai/dsh-client-ui-layout"));
  const publish = readFileSync(join(repoRoot, ".github", "workflows", "publish.yml"), "utf8");
  assert(publish.includes("run: node .github/scripts/prepare-host-package.mjs dsh --unscoped"), "publish prepares and verifies the unscoped archive");
  const clientSource = readFileSync(join(repoRoot, "dsh", "client.ts"), "utf8");
  assert(clientSource.includes(`id: "${pkg.name}"`), "the scoped bundle registers under its package name");
  assert(clientSource.includes(`openBundle?.("${pkg.name}")`), "the update pill opens this bundle's plugin page, rewritten for the twin");

  // ---------- persistent Python worker pool ----------
  {
    const { PythonWorkerPool, sharedWorkerPool } = await import("../scripts/worker-pool.mjs");
    const { resolvePython } = await import("../scripts/venv-python.mjs");
    const { copyFileSync, mkdirSync, writeFileSync } = await import("node:fs");
    const poolDir = join(temp, "worker-pool-tools");
    mkdirSync(poolDir, { recursive: true });
    copyFileSync(join(repoRoot, "tools", "_worker.py"), join(poolDir, "_worker.py"));
    copyFileSync(join(repoRoot, "tools", "_subproc.py"), join(poolDir, "_subproc.py"));
    writeFileSync(join(poolDir, "cli_budgets.json"), "{}\n");
    writeFileSync(
      join(poolDir, "probe.py"),
      [
        "import json, os, sys, time",
        "def main():",
        "    mode = sys.argv[1]",
        "    if mode == 'sleep':",
        "        time.sleep(30)",
        "    if mode == 'crash':",
        "        os._exit(2)",
        "    if mode == 'retire':",
        "        import _worker",
        "        _worker.request_retire()",
        "    if mode == 'boom':",
        "        raise RuntimeError('token=secret123 exploded')",
        "    print(json.dumps({'mode': mode, 'pid': os.getpid()}))",
      ].join("\n") + "\n",
    );
    const fallbacks: string[] = [];
    const pool = new PythonWorkerPool({
      pythonBin: () => resolvePython(repoRoot),
      toolsDir: poolDir,
      fallback: async (script, args) => {
        fallbacks.push(`${script}:${args[0]}`);
        return JSON.stringify({ fallback: true });
      },
      maxIdle: 2,
    });
    try {
      // 1. Warm reuse: consecutive calls share the same worker PID
      const r1 = JSON.parse(await pool.run("probe.py", ["ok1"], 10_000));
      const r2 = JSON.parse(await pool.run("probe.py", ["ok2"], 10_000));
      assert.equal(r1.mode, "ok1");
      assert.equal(r2.mode, "ok2");
      assert.equal(r1.pid, r2.pid, "consecutive pooled calls reuse the same warm worker");

      // 2. quotes/klines share the warm pool; retire retires the worker; fallback evicts idle workers within maxIdle
      const singleBudgetPool = new PythonWorkerPool({
        pythonBin: () => resolvePython(repoRoot),
        toolsDir: poolDir,
        fallback: async (script, args) => {
          fallbacks.push(`${script}:${args[0]}`);
          return JSON.stringify({ fallback: true });
        },
        maxIdle: 1,
      });
      try {
        const before = JSON.parse(await singleBudgetPool.run("probe.py", ["ok1"], 10_000));
        const retired = JSON.parse(await singleBudgetPool.run("probe.py", ["retire"], 10_000));
        assert.equal(retired.pid, before.pid, "retire command ran on the warm worker");
        const afterRetire = JSON.parse(await singleBudgetPool.run("probe.py", ["ok2"], 10_000));
        assert.notEqual(afterRetire.pid, before.pid, "retire=true discarded the worker so the next call gets a fresh PID");
        const boom = JSON.parse(await singleBudgetPool.run("probe.py", ["boom"], 10_000));
        assert.equal(boom.error, "Python command failed (RuntimeError)", "unhandled worker exception surfaces scrubbed error type");
        process.env.STOCK_DSH_NO_POOL = "1";
        try {
          const q = JSON.parse(await singleBudgetPool.run("stock_data.py", ["quotes", "600519"], 10_000));
          assert.equal(q.fallback, true);
        } finally {
          delete process.env.STOCK_DSH_NO_POOL;
        }
        const afterFallback = JSON.parse(await singleBudgetPool.run("probe.py", ["ok3"], 10_000));
        assert.notEqual(afterFallback.pid, afterRetire.pid, "fallback execution evicted the idle worker to stay within maxIdle=1");
        assert.deepEqual(fallbacks, ["stock_data.py:quotes"]);
      } finally {
        singleBudgetPool.dispose();
      }

      // 3. Mid-flight timeout kills worker and next call recovers on a fresh PID
      const timedOut = JSON.parse(await pool.run("probe.py", ["sleep"], 150));
      assert.ok(typeof timedOut.error === "string");
      assert.throws(() => process.kill(r1.pid, 0), { code: "ESRCH" }, "a timed-out worker must have exited before reuse");
      const r3 = JSON.parse(await pool.run("probe.py", ["after_timeout"], 10_000));
      assert.equal(r3.mode, "after_timeout");
      assert.notEqual(r3.pid, r1.pid, "timed-out worker is discarded and replaced");

      // 4. Mid-flight AbortSignal cancels and cleans up worker
      const ac = new AbortController();
      setTimeout(() => ac.abort(), 80);
      const midAbort = JSON.parse(await pool.run("probe.py", ["sleep"], 10_000, ac.signal));
      assert.ok(typeof midAbort.error === "string");
      assert.throws(() => process.kill(r3.pid, 0), { code: "ESRCH" }, "an aborted worker must exit before its slot is free");

      // 5. Worker crash (EOF/exit 2) recovers cleanly on next call
      const crashed = JSON.parse(await pool.run("probe.py", ["crash"], 10_000));
      assert.ok(typeof crashed.error === "string");
      const r4 = JSON.parse(await pool.run("probe.py", ["after_crash"], 10_000));
      assert.equal(r4.mode, "after_crash");

      // 6. Pre-aborted signal rejects cleanly without spawning
      const preAbort = new AbortController();
      preAbort.abort();
      const preRes = JSON.parse(await pool.run("probe.py", ["ok"], 10_000, preAbort.signal));
      assert.ok(typeof preRes.error === "string");

      // 7. maxConcurrent bounds parallel executions and queued aborts reject immediately without leaking slots
      let current = 0;
      let peak = 0;
      const bounded = new PythonWorkerPool({
        pythonBin: () => resolvePython(repoRoot),
        toolsDir: poolDir,
        fallback: async () => {
          current += 1;
          peak = Math.max(peak, current);
          await new Promise(r => setTimeout(r, 40));
          current -= 1;
          return JSON.stringify({ ok: true });
        },
        maxIdle: 2,
        maxConcurrent: 2,
      });
      process.env.STOCK_NO_POOL = "1";
      try {
        const queuedAbort = new AbortController();
        const jobs = [
          bounded.run("probe.py", ["ok"], 10_000),
          bounded.run("probe.py", ["ok"], 10_000),
          bounded.run("probe.py", ["ok"], 10_000, queuedAbort.signal),
          bounded.run("probe.py", ["ok"], 10_000),
        ];
        queuedAbort.abort();
        const results = (await Promise.all(jobs)).map(s => JSON.parse(s));
        assert.equal(peak, 2, "maxConcurrent=2 caps concurrent executions");
        assert.ok(typeof results[2].error === "string", "queued abort returns error immediately");
        assert.equal(results[0].ok, true);
        assert.equal(results[1].ok, true);
        assert.equal(results[3].ok, true);
      } finally {
        delete process.env.STOCK_NO_POOL;
        bounded.dispose();
      }

      // 8. dispose() drains queued waiters and never falls back after disposal
      let fallbackAfterDispose = 0;
      const draining = new PythonWorkerPool({
        pythonBin: () => resolvePython(repoRoot),
        toolsDir: poolDir,
        fallback: async () => {
          fallbackAfterDispose += 1;
          return JSON.stringify({ fallback: true });
        },
        maxIdle: 1,
        maxConcurrent: 1,
      });
      const inFlight = draining.run("probe.py", ["sleep"], 10_000);
      const queued = draining.run("probe.py", ["ok1"], 10_000);
      await new Promise(r => setTimeout(r, 40));
      draining.dispose();
      const [inFlightRes, queuedRes, afterDisposeRes] = (await Promise.all([
        inFlight,
        queued,
        draining.run("probe.py", ["ok2"], 10_000),
      ])).map(s => JSON.parse(s));
      assert.ok(typeof inFlightRes.error === "string", "active call settles with error on dispose");
      assert.ok(typeof queuedRes.error === "string", "queued call settles with error on dispose");
      assert.ok(typeof afterDisposeRes.error === "string", "post-dispose call settles with error");
      assert.equal(fallbackAfterDispose, 0, "dispose must never spawn fallback processes for queued/late calls");

      // 9. envFingerprint invalidates idle workers when process.env changes
      const beforeEnv = JSON.parse(await pool.run("probe.py", ["env1"], 10_000));
      process.env.STOCK_TEST_ENV_FLIP = "v1";
      try {
        const afterEnv = JSON.parse(await pool.run("probe.py", ["env2"], 10_000));
        assert.notEqual(afterEnv.pid, beforeEnv.pid, "env change discards stale idle worker and spawns fresh PID");
      } finally {
        delete process.env.STOCK_TEST_ENV_FLIP;
      }

      // 10. sharedWorkerPool reuses one instance per key until disposed
      const sharedA = sharedWorkerPool("test:shared", {
        pythonBin: () => resolvePython(repoRoot),
        toolsDir: poolDir,
        fallback: async () => JSON.stringify({ fallback: true }),
      });
      const sharedB = sharedWorkerPool("test:shared", {
        pythonBin: () => resolvePython(repoRoot),
        toolsDir: poolDir,
        fallback: async () => JSON.stringify({ fallback: true }),
      });
      assert.strictEqual(sharedA, sharedB, "sharedWorkerPool returns same pool for same key");
      sharedA.dispose();
      const sharedC = sharedWorkerPool("test:shared", {
        pythonBin: () => resolvePython(repoRoot),
        toolsDir: poolDir,
        fallback: async () => JSON.stringify({ fallback: true }),
      });
      assert.notStrictEqual(sharedC, sharedA, "sharedWorkerPool replaces disposed pool");
      sharedC.dispose();

      // 11. synchronous setup failure in acquireWorker() releases its concurrency slot
      let failSetup = true;
      const flaky = new PythonWorkerPool({
        pythonBin: () => {
          if (failSetup) throw new Error("spawn setup failed");
          return resolvePython(repoRoot);
        },
        toolsDir: poolDir,
        fallback: async () => JSON.stringify({ fallback: true }),
        maxIdle: 1,
        maxConcurrent: 1,
      });
      try {
        await assert.rejects(() => flaky.run("probe.py", ["ok1"], 10_000), /spawn setup failed/);
        failSetup = false;
        const recovered = JSON.parse(await flaky.run("probe.py", ["ok2"], 10_000));
        assert.equal(recovered.mode, "ok2", "slot released after synchronous acquireWorker() failure");
      } finally {
        flaky.dispose();
      }
    } finally {
      pool.dispose();
    }
  }

  {
    // Sankey income-flow & 7-day market calendar HTTP routes (happy + error + clamping + sanitization)
    const file = join(temp, "sankey-cal.json");
    writeWatchlist(file, ["NVDA", "301526", "sh000001"]);
    const seen: Array<{ script: string; args: string[] }> = [];
    let failNextCalendar = false;
    let failNextSankey = false;
    const dashboard = createDashboardHandler({
      webDir,
      watchlistFile: file,
      runPy: async (script, args) => {
        seen.push({ script, args });
        if (script === "stock_data.py" && args[0] === "income_flow") {
          if (failNextSankey) return JSON.stringify({ error: "secret https://internal.local/token=abc" });
          return JSON.stringify({
            symbol: args[1],
            freq: args[3],
            currency: "USD",
            source: "yfinance",
            warnings: ["正常提示", "Traceback /Users/dev/secret.py"],
            periods: [
              {
                date: "2026-07-31",
                label: "2026 Q3",
                revenue: 35000,
                revenue_yoy: 90,
                cost_of_revenue: 9000,
                cost_pct: 25.7,
                gross_profit: 26000,
                gross_margin: 74.3,
                gross_yoy: 95,
                opex_items: [{ key: "rd", label: "研发费用", amount: 3400, pct: 9.7, yoy: 40 }],
                operating_expense: 3400,
                operating_income: 22600,
                operating_margin: 64.6,
                operating_yoy: 100,
                tax: 3000,
                tax_pct: 8.6,
                interest: 100,
                interest_pct: 0.3,
                other_net: 0,
                net_income: 19500,
                net_margin: 55.7,
                net_income_yoy: 110,
                is_financial_like: false,
                segments: [],
                segments_note: null,
                segments_exact: false,
                can_sankey: true,
                non_sankey_reason: null,
              },
            ],
          });
        }
        if (script === "trading_calendar.py" && args[0] === "events") {
          if (failNextCalendar) return JSON.stringify({ error: "private upstream failure" });
          return JSON.stringify({
            start_date: "2026-12-28",
            end_date: "2027-01-03",
            total_events: 1,
            days: [{ date: "2026-12-28", day: 28, weekday: "一", is_today: true, count: 1 }],
            events: [
              {
                date: "2026-12-28",
                category: "unlock",
                symbol: "301526",
                name: "国际复材",
                title: "首发原股东限售股份",
                detail: "首发原股东限售股份 · 236,648.51万股",
                status: "解禁",
                source: "东方财富",
                in_watchlist: true,
              },
            ],
            warnings: ["财报预约日历暂不可用", "https://secret.example/api"],
          });
        }
        return JSON.stringify({});
      },
    });
    try {
      const sankeyRes = await call(dashboard, get("/stock-analysis/api/fundamentals?symbol=NVDA&view=sankey&freq=annual"));
      assert.equal(sankeyRes.status(), 200);
      const sankeyBody = sankeyRes.json() as { freq: string; warnings: string[]; periods: Array<{ revenue: number }> };
      assert.equal(sankeyBody.freq, "annual");
      assert.equal(sankeyBody.periods[0].revenue, 35000);
      assert.deepEqual(sankeyBody.warnings, ["正常提示"], "local paths/tracebacks stripped from warnings");
      assert.ok(seen.some(c => c.script === "stock_data.py" && c.args[0] === "income_flow" && c.args.includes("annual")));

      // Explicit index rejected on sankey view
      const idxRes = await call(dashboard, get("/stock-analysis/api/fundamentals?symbol=sh000001&view=sankey"));
      assert.equal(idxRes.status(), 400);

      // Sankey provider error masked to clean 502
      failNextSankey = true;
      const sankeyErr = await call(dashboard, get("/stock-analysis/api/fundamentals?symbol=NVDA&view=sankey"));
      assert.equal(sankeyErr.status(), 502);
      assert.doesNotMatch(JSON.stringify(sankeyErr.json()), /internal\.local|token/);
      failNextSankey = false;

      // Calendar happy path + warning sanitization
      const calRes = await call(dashboard, get("/stock-analysis/api/calendar?days=7"));
      assert.equal(calRes.status(), 200);
      const calBody = calRes.json() as { total_events: number; warnings: string[]; events: Array<{ symbol: string; in_watchlist: boolean }> };
      assert.equal(calBody.total_events, 1);
      assert.equal(calBody.events[0].symbol, "301526");
      assert.equal(calBody.events[0].in_watchlist, true);
      assert.deepEqual(calBody.warnings, ["财报预约日历暂不可用"], "URLs stripped from calendar warnings");
      assert.ok(seen.some(c => c.script === "trading_calendar.py" && c.args[0] === "events" && c.args.includes("NVDA,301526,sh000001")));

      // Empty `days=` defaults to 7; over-range clamps to 14; POST returns 405; error masked to 502
      seen.length = 0;
      await call(dashboard, get("/stock-analysis/api/calendar?days="));
      assert.equal(seen[0].args[seen[0].args.indexOf("--days") + 1], "7");
      seen.length = 0;
      await call(dashboard, get("/stock-analysis/api/calendar?days=99"));
      assert.equal(seen[0].args[seen[0].args.indexOf("--days") + 1], "14");
      assert.equal((await call(dashboard, post("/stock-analysis/api/calendar", {}))).status(), 405);

      failNextCalendar = true;
      const calErr = await call(dashboard, get("/stock-analysis/api/calendar?days=7"));
      assert.equal(calErr.status(), 502);
      assert.doesNotMatch(JSON.stringify(calErr.json()), /private upstream/);
    } finally {
      dashboard.dispose();
    }
  }

  console.log("dsh dashboard: snapshot, warmer freshness, failures, watchlist, security, assets, worker pool, and package manifest passed");
} finally {
  Date.now = realNow;
  rmSync(temp, { recursive: true, force: true });
}
