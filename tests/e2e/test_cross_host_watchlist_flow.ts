/**
 * Q4 Cross-host default-config watchlist workflow test.
 *
 * Verifies under default host configuration (no STOCK_WATCHLIST_FILE override,
 * isolated temp HOME/DSH_HOME):
 *   1. Add (including duplicate alias deduplication)
 *   2. Read across pi, dsh, openclaw, and hermes
 *   3. Batch analysis + snapshot digest (Q1 data_quality + Q3 prioritized digest)
 *   4. Remove
 *   5. Re-read (partial removal and empty-list consistency)
 */
import assert from "node:assert/strict";
import { execFileSync, spawn } from "node:child_process";
import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { createDashboard } from "../../dashboard/handler.js";
import { createDashboardHandler } from "../../dsh/dashboard.js";
import { venvPythonPath } from "../../scripts/venv-python.mjs";
import { loadLLMHost } from "./llm-host.js";

const repoRoot = resolve(dirname(fileURLToPath(import.meta.url)), "..", "..");
const webDir = join(repoRoot, "dashboard", "web");
const python = venvPythonPath(repoRoot);

const home = mkdtempSync(join(tmpdir(), "q4-cross-host-"));
const originalEnv = { ...process.env };

function runHermesTool(toolName: string, args: Record<string, unknown>, env: NodeJS.ProcessEnv) {
  const script = `
import json, sys
sys.path.insert(0, ${JSON.stringify(repoRoot)})
from hermes.tools import _dispatch_tool
print(_dispatch_tool(sys.argv[1], json.loads(sys.argv[2])))
`;
  const out = execFileSync(python, ["-c", script, toolName, JSON.stringify(args)], {
    cwd: repoRoot,
    env,
    encoding: "utf8",
  });
  return JSON.parse(out);
}

async function runMcpTool(toolName: string, args: Record<string, unknown>, env: NodeJS.ProcessEnv) {
  const proc = spawn(python, [join(repoRoot, "mcp_host", "server.py")], {
    cwd: repoRoot,
    env,
    stdio: ["pipe", "pipe", "pipe"],
  });
  const requests = [
    JSON.stringify({ jsonrpc: "2.0", id: 1, method: "initialize", params: { protocolVersion: "2025-06-18", capabilities: {}, clientInfo: { name: "q4", version: "1" } } }),
    JSON.stringify({ jsonrpc: "2.0", method: "notifications/initialized" }),
    JSON.stringify({ jsonrpc: "2.0", id: 2, method: "tools/call", params: { name: toolName, arguments: args } }),
  ].join("\n") + "\n";
  proc.stdin.write(requests);
  const callResp = await new Promise<{ result: { content: { text: string }[] } }>((resolveResp, rejectResp) => {
    let buf = "";
    let stderr = "";
    let matched: { result: { content: { text: string }[] } } | null = null;
    proc.stdout.setEncoding("utf8");
    proc.stderr.setEncoding("utf8");
    proc.stderr.on("data", chunk => { stderr += chunk; });
    proc.stdout.on("data", chunk => {
      buf += chunk;
      const lines = buf.split("\n");
      buf = lines.pop() ?? "";
      for (const line of lines) {
        if (!line.trim()) continue;
        const msg = JSON.parse(line);
        if (msg.id === 2) {
          matched = msg;
          proc.stdin.end();
        }
      }
    });
    proc.on("error", rejectResp);
    proc.on("close", code => {
      if (matched) resolveResp(matched);
      else rejectResp(new Error(`MCP exited ${code} before responding: ${stderr.trim()}`));
    });
  });
  return JSON.parse(callResp.result.content[0].text);
}

async function run() {
  try {
    const dshHome = join(home, ".dsh");
    const env: NodeJS.ProcessEnv = {
      ...process.env,
      HOME: home,
      USERPROFILE: home,
      DSH_HOME: dshHome,
    };
    delete env.STOCK_WATCHLIST_FILE;
    Object.assign(process.env, env);
    delete process.env.STOCK_WATCHLIST_FILE;

    const dshWatchlistFile = join(dshHome, "stock-analysis", "watchlist.json");
    const piWatchlistFile = join(home, ".pi", "stock-analysis", "watchlist.json");

    const dshDashboard = createDashboardHandler({
      runPy: async () => "{}",
      watchlistFile: dshWatchlistFile,
      webDir,
    });
    const piDashboard = createDashboard({
      runPy: async () => "{}",
      watchlistFile: piWatchlistFile,
    });

    // 1. Add via default dashboard paths (including duplicate alias sh600519)
    const addDsh = await dshDashboard.api(
      "/api/watchlist",
      "POST",
      new URLSearchParams(),
      async () => JSON.stringify({ op: "add", symbols: ["600519", "AAPL", "sh600519"] }),
    );
    assert.equal(addDsh.status, 200);
    assert.deepEqual((addDsh.value as { symbols: string[] }).symbols, ["600519", "AAPL"]);

    const addPi = await piDashboard.api(
      "/api/watchlist",
      "POST",
      new URLSearchParams(),
      async () => JSON.stringify({ op: "add", symbols: ["00700.HK", "000700.hk", "AAPL"] }),
    );
    assert.equal(addPi.status, 200);
    assert.deepEqual((addPi.value as { symbols: string[] }).symbols, ["00700.HK", "AAPL"]);

    // 2. Read via default host tool paths (pi, dsh, openclaw, hermes)
    const [piTools, dshTools, openclawTools] = await Promise.all([
      loadLLMHost("pi"),
      loadLLMHost("dsh"),
      loadLLMHost("openclaw"),
    ]);

    const readHost = async (tools: Awaited<ReturnType<typeof loadLLMHost>>) => {
      const tool = tools.find(t => t.name === "get_watchlist")!;
      return JSON.parse((await tool.execute("q4-read", {})).content[0].text);
    };

    assert.deepEqual((await readHost(dshTools)).symbols, ["600519", "AAPL"], "dsh default read");
    assert.deepEqual((await readHost(openclawTools)).symbols, ["600519", "AAPL"], "openclaw default read");
    assert.deepEqual(runHermesTool("get_watchlist", {}, env).symbols, ["600519", "AAPL"], "hermes default read");
    assert.deepEqual((await runMcpTool("get_watchlist", {}, env)).symbols, ["600519", "AAPL"], "mcp default read");
    assert.deepEqual((await readHost(piTools)).symbols, ["00700.HK", "AAPL"], "pi default read");

    // 3a. Batch analysis deduplication + watchlist context Q1 data_quality (offline stubbed gather)
    const batchOut = JSON.parse(
      execFileSync(
        python,
        [
          "-c",
          `
import json, sys
sys.path.insert(0, ${JSON.stringify(join(repoRoot, "tools"))})
import watchlist, watchlist_context
calls = []
def fake_gather(sym, session=None):
    calls.append(sym)
    return {
        "quote": {"name": sym, "price": 1500.0 if "600519" in sym else 210.0, "source": "stub_feed", "data_as_of": "2026-03-03"},
        "technical": {"signal_score": 72, "trend": {"overall": "bullish"}, "buy_signal": True},
        "risk": {"risk_level": "low", "veto_buy": False},
    }
watchlist.gather_analysis = fake_gather
watchlist_context._run_json = lambda *a, **kw: {"anomalies": []}
batch = watchlist.analyze_watchlist(["600519", "sh600519", "AAPL"], workers=2)
ctx = watchlist_context.build_context(["600519", "sh600519", "AAPL"], workers=2)
print(json.dumps({"calls": calls, "batch": batch, "ctx": ctx}, ensure_ascii=False))
`,
        ],
        { cwd: repoRoot, env, encoding: "utf8" },
      ),
    );
    assert.equal(batchOut.batch.summary.total, 2);
    assert.equal(batchOut.batch.summary.success, 2);
    assert.equal(batchOut.ctx.summary.total, 2);
    assert.equal(batchOut.ctx.summary.success, 2);
    assert.equal(batchOut.ctx.data_quality.as_of, "2026-03-03");
    assert.equal(batchOut.ctx.data_quality.source, "stub_feed");
    assert.ok(batchOut.ctx.data_quality.comparability.some((c: string) => c.includes("Mixed markets")));

    // 3b. Snapshot digest across hosts: both omitting and supplying optional `rules`
    const snapshotBase = {
      previous: {
        as_of: "2026-03-02",
        "600519": { price: 1520, trend: "bullish", risk_level: "low" },
        AAPL: { price: 210, risk_level: "low" },
      },
      current: {
        as_of: "2026-03-03",
        "600519": { price: 1480, trend: "bearish", risk_level: "high" },
        AAPL: { price: 212, risk_level: null },
      },
    };
    const snapshotWithRules = {
      ...snapshotBase,
      rules: [{ symbol: "600519", field: "price", op: "<=", value: 1500, label: "买点触发" }],
    };

    for (const [label, tools] of [
      ["pi", piTools],
      ["dsh", dshTools],
      ["openclaw", openclawTools],
    ] as const) {
      const tool = tools.find(t => t.name === "compare_analysis_snapshots")!;
      const withoutRules = JSON.parse((await tool.execute(`q4-digest-base-${label}`, snapshotBase)).content[0].text);
      assert.equal(withoutRules.digest.counts.first_triggered, 0, `${label} omit rules`);
      const withRules = JSON.parse((await tool.execute(`q4-digest-${label}`, snapshotWithRules)).content[0].text);
      assert.equal(withRules.digest.counts.thesis_changes, 1, `${label} thesis_changes`);
      assert.equal(withRules.digest.counts.risks, 1, `${label} risks`);
      assert.equal(withRules.digest.counts.first_triggered, 1, `${label} first_triggered`);
      assert.equal(withRules.digest.counts.evidence_gaps, 1, `${label} evidence_gaps`);
      assert.equal(withRules.data_quality.as_of, "2026-03-03", `${label} data_quality.as_of`);
    }
    const hermesDigest = runHermesTool("compare_analysis_snapshots", snapshotWithRules, env);
    assert.equal(hermesDigest.digest.counts.thesis_changes, 1, "hermes thesis_changes");
    assert.equal(hermesDigest.digest.counts.first_triggered, 1, "hermes first_triggered");

    // 3c. validate_backtest optional parameter proof at real host boundary (omit vs supply cost_multipliers + benchmark_bars)
    const bars = Array.from({ length: 100 }, (_, i) => {
      const d = new Date(Date.UTC(2025, 0, 2 + i));
      const close = Number((100 + i * 0.2 + Math.sin(i / 4) * 3).toFixed(4));
      return { date: d.toISOString().slice(0, 10), open: close, high: close + 1, low: close - 1, close, volume: 10000 };
    });
    const baseRobust = {
      datasets: [{ symbol: "AAPL", price_basis: "qfq", bars }],
      strategies: [{
        name: "rsi_demo",
        strategy: {
          simulation: { execution: "next_open", commission: 0.001, slippage: 0.001, stamp_tax: 0 },
          entry: { logic: "all", conditions: [{ indicator: "rsi", period: 14, operator: "<", value: 45 }] },
          exit: { logic: "any", conditions: [{ indicator: "rsi", period: 14, operator: ">", value: 60 }] },
          position: { size: 0.9 },
        },
      }],
      train_bars: 50,
      test_bars: 30,
    };
    const dshValidate = dshTools.find(t => t.name === "validate_backtest")!;
    const omitRes = JSON.parse((await dshValidate.execute("q2-omit", baseRobust)).content[0].text);
    assert.equal(omitRes.datasets[0].benchmark_attribution.rsi_demo.available, false);
    const supplyRes = JSON.parse(
      (await dshValidate.execute("q2-supply", { ...baseRobust, cost_multipliers: [1.0, 2.0], benchmark_bars: bars, benchmark_symbol: "SPY" })).content[0].text,
    );
    assert.equal(supplyRes.datasets[0].benchmark_attribution.rsi_demo.available, true);
    assert.deepEqual(
      supplyRes.datasets[0].cost_sensitivity.rsi_demo.scenarios.map((s: { multiplier: number }) => s.multiplier),
      [1.0, 2.0],
    );

    // 4. Remove one symbol on each default store
    const rmDsh = await dshDashboard.api(
      "/api/watchlist",
      "POST",
      new URLSearchParams(),
      async () => JSON.stringify({ op: "remove", symbols: ["600519"] }),
    );
    assert.equal(rmDsh.status, 200);
    assert.deepEqual((rmDsh.value as { symbols: string[] }).symbols, ["AAPL"]);

    const rmPi = await piDashboard.api(
      "/api/watchlist",
      "POST",
      new URLSearchParams(),
      async () => JSON.stringify({ op: "remove", symbols: ["700.HK"] }),
    );
    assert.equal(rmPi.status, 200);
    assert.deepEqual((rmPi.value as { symbols: string[] }).symbols, ["AAPL"]);

    // 5a. Re-read across all hosts after partial removal
    assert.deepEqual((await readHost(dshTools)).symbols, ["AAPL"], "dsh re-read");
    assert.deepEqual((await readHost(openclawTools)).symbols, ["AAPL"], "openclaw re-read");
    assert.deepEqual(runHermesTool("get_watchlist", {}, env).symbols, ["AAPL"], "hermes re-read");
    assert.deepEqual((await runMcpTool("get_watchlist", {}, env)).symbols, ["AAPL"], "mcp re-read");
    assert.deepEqual((await readHost(piTools)).symbols, ["AAPL"], "pi re-read");

    // 5b. Remove last symbol and verify empty re-read consistency
    await dshDashboard.api(
      "/api/watchlist",
      "POST",
      new URLSearchParams(),
      async () => JSON.stringify({ op: "remove", symbols: ["AAPL"] }),
    );
    await piDashboard.api(
      "/api/watchlist",
      "POST",
      new URLSearchParams(),
      async () => JSON.stringify({ op: "remove", symbols: ["AAPL"] }),
    );

    assert.deepEqual((await readHost(dshTools)).symbols, [], "dsh empty re-read");
    assert.deepEqual((await readHost(openclawTools)).symbols, [], "openclaw empty re-read");
    assert.deepEqual(runHermesTool("get_watchlist", {}, env).symbols, [], "hermes empty re-read");
    assert.deepEqual((await runMcpTool("get_watchlist", {}, env)).symbols, [], "mcp empty re-read");
    assert.deepEqual((await readHost(piTools)).symbols, [], "pi empty re-read");

    console.log("Q4 cross-host default-config watchlist flow passed (pi, dsh, openclaw, hermes, mcp)");
  } finally {
    for (const key of ["HOME", "USERPROFILE", "DSH_HOME", "STOCK_WATCHLIST_FILE"]) {
      if (originalEnv[key] === undefined) delete process.env[key];
      else process.env[key] = originalEnv[key];
    }
    rmSync(home, { recursive: true, force: true });
  }
}

await run();
