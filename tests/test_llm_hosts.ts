import assert from "node:assert/strict";
import { mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { loadLLMHost, timedStage } from "./e2e/llm-host.js";

const expected = JSON.parse(readFileSync(new URL("../openclaw/openclaw.plugin.json", import.meta.url), "utf8")) as {
  contracts: { tools: string[] };
};
for (const host of ["pi", "openclaw", "dsh"]) {
  const tools = await loadLLMHost(host);
  assert.deepEqual(tools.map(t => t.name).sort(), [...expected.contracts.tools].sort(), `${host}: complete registration`);
  for (const [name, args] of [
    ["get_market_capabilities", { market: "HK" }],
    ["parse_stock_list", { text: "NVDA AAPL" }],
    ["analyze_intraday_t0", { bars: [] }],
  ] as const) {
    const tool = tools.find(t => t.name === name)!;
    assert.equal(tool.parameters.type, "object", `${host}: real JSON schema`);
    const result = JSON.parse((await tool.execute("offline-llm-adapter", args)).content[0].text);
    if (name === "get_market_capabilities") {
      assert.equal(result.market, "HK");
      assert(result.unsupported.some((item: { tool: string }) => item.tool === "get_capital_flow"));
    } else if (name === "analyze_intraday_t0") {
      assert.equal(result.support_level, "unavailable");
      assert.deepEqual(result.no_trade_conditions, ["minute_bars_missing"]);
    } else {
      assert.deepEqual(result.items.map((item: { symbol: string }) => item.symbol).sort(), ["AAPL", "NVDA"]);
    }
  }
  console.log(`${host}: LLM tool schemas and real Python dispatch passed`);
}
await assert.rejects(loadLLMHost("unknown"), /Expected pi, openclaw or dsh/);

const piTools = await loadLLMHost("pi");
const invalidMarket = await piTools.find(tool => tool.name === "get_market_capabilities")!
  .execute("invalid-market", {market: "INVALID"});
assert.equal(JSON.parse(invalidMarket.content[0].text).error, "Python command failed (exit 2); check interpreter/dependencies");

const timingLogs: string[] = [];
const originalError = console.error;
console.error = (...args: unknown[]) => { timingLogs.push(args.join(" ")); };
try {
  assert.equal(await timedStage("model:1", async () => "private answer"), "private answer");
  await assert.rejects(timedStage("tool:parse_stock_list", async () => {
    throw new Error("private error");
  }), /private error/);
} finally {
  console.error = originalError;
}
assert.match(timingLogs[0], /model:1 seconds=\d+\.\d+/);
assert.match(timingLogs[1], /tool:parse_stock_list seconds=\d+\.\d+/);
assert(!timingLogs.join(" ").includes("private"));

const home = mkdtempSync(join(tmpdir(), "stock-watchlist-"));
const originalEnv = { ...process.env };
try {
  Object.assign(process.env, { HOME: home, USERPROFILE: home, DSH_HOME: join(home, ".dsh") });
  delete process.env.STOCK_WATCHLIST_FILE;
  for (const [dir, symbol] of [[".pi", "AAPL"], [".dsh", "MSFT"]]) {
    const root = join(home, dir, "stock-analysis");
    mkdirSync(root, { recursive: true });
    writeFileSync(join(root, "watchlist.json"), JSON.stringify({ symbols: [symbol] }));
  }
  for (const host of ["pi", "dsh", "openclaw"]) {
    const tool = (await loadLLMHost(host)).find(t => t.name === "get_watchlist")!;
    const read = async () => JSON.parse((await tool.execute("list", {})).content[0].text).symbols;
    assert.deepEqual(await read(), [host === "pi" ? "AAPL" : "MSFT"], host);
    process.env.STOCK_WATCHLIST_FILE = join(home, "custom.json");
    writeFileSync(process.env.STOCK_WATCHLIST_FILE, '{"symbols":["NVDA"]}');
    assert.deepEqual(await read(), ["NVDA"], host);
    delete process.env.STOCK_WATCHLIST_FILE;
  }
} finally {
  for (const key of ["HOME", "USERPROFILE", "DSH_HOME", "STOCK_WATCHLIST_FILE"]) {
    if (originalEnv[key] === undefined) delete process.env[key];
    else process.env[key] = originalEnv[key];
  }
  rmSync(home, { recursive: true, force: true });
}
