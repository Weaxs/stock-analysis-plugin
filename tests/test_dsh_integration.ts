// Layer 1 integration: dsh plugin registration.
//
// Loads dsh/index.ts via jiti with @deepseek-ai/dsh-tools aliased to a stub
// (defineTool is identity, so the options object is captured verbatim).
// Verifies:
//   - the plugin exports the cordis function-plugin form (name/inject/apply)
//   - all 75 tools register, aligned with the canonical cross-host tool list
//     (openclaw.plugin.json contracts.tools — the repo invariant says every
//     host exposes the same set)
//   - the dsh bundle manifest (package.json dsh.bundle.patch + cordis.patch.yml)
//     is wired for the profile loader
//   - every tool's execute() dispatches to a tools/*.py CLI (stubbed executor)
//   - every skills/*/SKILL.md registers as a dsh skill

import { existsSync, readFileSync, readdirSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { dirname, join } from "node:path";
import { createJiti } from "jiti";

const here = dirname(fileURLToPath(import.meta.url));
const repoRoot = join(here, "..");

interface ToolDef {
  name: string;
  description: string;
  parameters: Record<string, unknown>;
  output: {
    schema: { type: string };
    render: (args: unknown, value: string) => { type: string; text: string }[];
  };
  execute: (args: Record<string, unknown>, exec: unknown) => Promise<string>;
}

const tools: ToolDef[] = [];
const skills: { name: string; description: string; content: string; path?: string }[] = [];

const fakeCtx = {
  tools: {
    register(tool: ToolDef) {
      tools.push(tool);
    },
  },
  skills: {
    register(skill: (typeof skills)[number]) {
      skills.push(skill);
    },
  },
};

// --- Capture execFile calls without actually spawning Python --------------

const analysisInputCalls: {path: string; input: unknown}[] = [];
const execCalls: { script: string; args: string[] }[] = [];

const jiti = createJiti(fileURLToPath(import.meta.url), {
  alias: {
    "@deepseek-ai/dsh-tools": join(here, "_stubs/dsh-tools.ts"),
  },
});

const mod = (await jiti.import("../dsh/index.ts")) as {
  name: string;
  inject: string[];
  apply: (ctx: unknown) => void;
  __setExecutor: (fn: (bin: string, argv: string[], timeoutMs?: number, signal?: AbortSignal) => Promise<string>) => void;
  __defaultExecutor: (bin: string, argv: string[], timeoutMs?: number, signal?: AbortSignal) => Promise<string>;
};

mod.__setExecutor(async (_bin, argv) => {
  const [scriptPath, ...rest] = argv;
  if (scriptPath.endsWith("sector_rotation.py") || scriptPath.endsWith("stateless_analysis.py") || scriptPath.endsWith("trend_strategy.py")) { const path = rest[rest.indexOf("--input") + 1]; analysisInputCalls.push({path, input: JSON.parse(readFileSync(path, "utf8"))}); }
  execCalls.push({ script: scriptPath, args: rest });
  return `mock:${scriptPath}`;
});

mod.apply(fakeCtx);

// --- Assertions -----------------------------------------------------------

let failures = 0;
function assert(cond: boolean, msg: string) {
  if (!cond) {
    console.error(`  FAIL: ${msg}`);
    failures++;
  }
}

console.log("Plugin entry:");
assert(mod.name === "stock-analysis", `plugin name: ${mod.name}`);
assert(mod.inject.includes("tools"), "inject must include 'tools'");
assert(mod.inject.includes("skills"), "inject must include 'skills'");

console.log("Bundle manifest:");
const pkg = JSON.parse(readFileSync(join(repoRoot, "dsh/package.json"), "utf8")) as {
  name: string;
  dsh?: { bundle?: { patch?: string } };
};
assert(pkg.dsh?.bundle?.patch === "./cordis.patch.yml", "package.json must declare dsh.bundle.patch");
const patch = readFileSync(join(repoRoot, "dsh/cordis.patch.yml"), "utf8");
assert(patch.includes("insert:"), "cordis.patch.yml must insert an entry");
assert(
  patch.includes(`name: "${pkg.name}"`) || patch.includes(`name: '${pkg.name}'`),
  `cordis.patch.yml must reference the package name ${pkg.name}`
);

console.log("Tools registered:");
const canonical = JSON.parse(
  readFileSync(join(repoRoot, "openclaw/openclaw.plugin.json"), "utf8")
) as { contracts: { tools: string[] } };
const registeredNames = tools.map((t) => t.name).sort();
const canonicalNames = [...canonical.contracts.tools].sort();

const missingFromCode = canonicalNames.filter((n) => !registeredNames.includes(n));
const extraInCode = registeredNames.filter((n) => !canonicalNames.includes(n));
assert(
  missingFromCode.length === 0,
  `tools in canonical list but not registered: ${missingFromCode.join(", ")}`
);
assert(
  extraInCode.length === 0,
  `tools registered but missing from canonical list: ${extraInCode.join(", ")}`
);
assert(
  registeredNames.length === canonicalNames.length,
  `count mismatch: code=${registeredNames.length} canonical=${canonicalNames.length}`
);

const seen = new Set<string>();
for (const tool of tools) {
  assert(!seen.has(tool.name), `duplicate registration: ${tool.name}`);
  seen.add(tool.name);
  assert(!!tool.description, `${tool.name}: description empty`);
  assert(
    tool.parameters !== null && typeof tool.parameters === "object",
    `${tool.name}: parameters must be a schema map`
  );
  assert(tool.output?.schema?.type === "string", `${tool.name}: output schema must be a string`);
  const blocks = tool.output?.render({}, "x");
  assert(
    Array.isArray(blocks) && blocks[0]?.type === "text" && blocks[0]?.text === "x",
    `${tool.name}: output.render must relay the value as one text block`
  );
  assert(typeof tool.execute === "function", `${tool.name}: execute must be a function`);
}

if (failures === 0) {
  console.log(`  OK: ${tools.length} tools registered, canonical list aligned`);
}

const fundQuote = tools.find(t => t.name === "get_fund_quote");
assert(!!fundQuote, "get_fund_quote: not registered");
if (fundQuote) {
  assert(JSON.stringify(Object.keys(fundQuote.parameters)) === JSON.stringify(["symbol"]), "get_fund_quote: only symbol is accepted");
  const symbol = fundQuote.parameters.symbol as any;
  assert(symbol.type === "string" && symbol.required === true, "get_fund_quote: symbol must be a required string");
  for (const term of ["nav", "已披露日终净值", "非实时价", "accumulated_nav", "change_pct", "nav_date", "estimated_nav", "null", "QDII", "1-2 交易日"]) {
    assert(fundQuote.description.includes(term), `get_fund_quote: description missing ${term}`);
  }
  await fundQuote.execute({symbol: "018147"}, {});
  const call = execCalls.at(-1)!;
  assert(call.script.endsWith("stock_data.py") && JSON.stringify(call.args) === JSON.stringify(["fund_quote", "018147"]), "get_fund_quote: argv mismatch");
}
const quoteDescription = tools.find(t => t.name === "get_quote")!.description;
for (const term of ["get_fund_quote", "TIAAxxxxxx", "投顾组合", "无统一净值", "official_disclosures", "partial", "advisor_org", "search_partial"]) {
  assert(quoteDescription.includes(term), `get_quote: description missing ${term}`);
}

// --- Smoke-test every tool's execute() -----------------------------------

console.log("Tool execute() smoke test:");

const sampleArgs: Record<string, Record<string, unknown>> = {
  analyze_trend_strategy: { symbols: ["AAPL", "MSFT"] },
  calculate_rotation_metrics: {trade_counts: [{symbol: "XLK", buys: 4, wins: 3, streak: 2}]},
  backtest_rotation_allocation: {symbols: ["XLK", "XLE"], start_date: "2021-01-01", end_date: "2026-01-01"},
  "compare_stocks": {"companies": [{"symbol": "AAPL", "period": "2025", "metrics": [{"name": "pe", "value": 20, "unit": "multiple", "basis": "TTM"}]}, {"symbol": "MSFT", "period": "2025", "metrics": [{"name": "pe", "value": 30, "unit": "multiple", "basis": "TTM"}]}]},
  "analyze_disclosure_changes": {"previous": {"text": "利润下降", "source": "fixture:old", "period": "2024", "metrics": []}, "current": {"text": "利润增长", "source": "fixture:new", "period": "2025", "metrics": []}},
  "analyze_portfolio_risk": {"positions": [{"symbol": "AAPL", "price": 100, "quantity": 10, "currency": "USD"}], "base_currency": "USD", "cash": 100},
  "plan_portfolio_rebalance": {"base_currency": "USD", "cash": 100, "positions": [], "targets": [{"symbol": "AAPL", "weight": 1, "price": 100, "currency": "USD", "lot_size": 1}]},
  "calculate_position_size": {"equity": 100000, "cash": 20000, "entry_price": 100, "stop_price": 95, "risk_fraction": 0.01, "lot_size": 100},
  analyze_intraday_t0: { bars: [] },
  "analyze_event_study": {"prices": [{"date": "2026-01-02", "close": 100}, {"date": "2026-01-05", "close": 110}], "benchmark_prices": [{"date": "2026-01-02", "close": 100}, {"date": "2026-01-05", "close": 100}], "event_dates": ["2026-01-05"], "price_basis": "adjusted", "horizons": [0]},
  "validate_backtest": {"datasets": [], "strategies": []},
  "compare_analysis_snapshots": {"previous": {"价格": 10}, "current": {"价格": 12}},

  get_announcements: { symbol: "600519", category: "inquiry", start_date: "2026-01-01", end_date: "2026-10-01", top: 80 },
  get_us_holdings: { cik: "0001067983" },
  get_insider_trades: { symbol: "AAPL", days: 30, top: 2 },
  get_valuation_history: { symbol: "600519" },
  get_index_valuation: { symbol: "000300" },
  get_cds_index: { source: "cn", days: 60, index: "民企", tenor: "1Y" },
  get_macro_anchors: { group: "rates", days: 60 },
  get_earnings_calendar: { report_date: "2026-09-30", symbol: "600519" },
  get_shareholder_structure: { symbol: "600519", report_date: "2026-06-30" },
  get_etf_details: { symbol: "510300", benchmark: "sh000300" },
  get_dividends: { symbol: "600519" },
  get_kline: { symbol: "600519" },
  get_quote: { symbol: "600519" },
  get_fund_quote: { symbol: "018147" },
  get_capital_flow: {},
  get_news: { symbol: "600519" },
  get_financials: { symbol: "600519", periods: 4, annual: true },
  get_technical_analysis: { symbol: "600519", periods: "daily,weekly" },
  analyze_pattern: { symbol: "600519" },
  get_market_indices: {},
  get_sector_rankings: {},
  get_sector_constituents: { sector: "创新药" },
  resolve_stock_sectors: { symbol: "600519" },
  get_stock_info: { symbol: "600519" },
  get_chip_distribution: { symbol: "600519" },
  get_market_stats: {},
  get_limit_up_pool: {},
  get_dragon_tiger: {},
  get_hot_stocks: {},
  get_margin_trading: { symbol: "600519", include_ratio: true },
  get_northbound_flow: {},
  get_fundamental_context: { symbol: "600519" },
  screen_stocks: {},
  run_backtest: { strategy: "x.yaml", symbol: "600519" },
  evaluate_signal: { symbol: "600519", signal: "macd_golden_cross" },
  resolve_stock_name: { query: "贵州茅台" },
  check_trading_day: { market: "CN" },
  get_trading_days: { market: "CN" },
  get_trading_phase: { market: "CN" },
  calculate_ma: { symbol: "600519" },
  get_volume_analysis: { symbol: "600519" },
  search_stock_news: { query: "茅台" },
  search_comprehensive_intel: { symbol: "600519" },
  get_social_sentiment: { symbol: "AAPL" },
  get_trending_sentiment: {},
  extract_article: { url: "https://example.com", max_chars: 20000 },
  screen_risk: { symbol: "600519" },
  detect_market_regime: {},
  get_market_review: {},
  get_watchlist: {},
  run_watchlist_analysis: { symbols: "600519,000001" },
  detect_anomaly: { symbol: "600519" },
  diagnose_data_sources: {},
  get_market_capabilities: { market: "A" },
  render_stock_report: {
    report: {
      stock_name: "test",
      stock_code: "600519",
      decision_type: "hold",
      sentiment_score: 50,
      confidence: "low",
    },
    template: "brief",
  },
  render_market_report: { report: {}, save: true },
  build_watchlist_context: { symbols: "600519,AAPL" },
  analyze_position_context: {
    symbol: "600519",
    cost: 1500,
    quantity: 100,
    stop_loss: 1420,
    take_profit: 1680,
  },
  check_alert_rules: {
    symbol: "600519",
    rules: [{ type: "price_below", value: 1450 }],
  },
  record_signal: { symbol: "600519", direction: "buy", entry_price: 1500 },
  evaluate_signals: {},
  get_signal_summary: {},
  get_review_history: { limit: 5 },
  parse_stock_list: { text: "600519,AAPL" },
};

for (const tool of tools) {
  const args = sampleArgs[tool.name] ?? {};
  const before = execCalls.length;
  let result: string | undefined;
  try {
    result = await tool.execute(args, {});
  } catch (err) {
    assert(false, `${tool.name}: execute threw: ${(err as Error).message}`);
    continue;
  }
  assert(typeof result === "string", `${tool.name}: execute must return the raw stdout string`);
  assert(execCalls.length > before, `${tool.name}: execute did not call Python`);
  const lastCall = execCalls[execCalls.length - 1];
  const scriptPath = lastCall.script.replace(/\\/g, "/"); // tolerate Windows separators
  assert(
    scriptPath.endsWith(".py") && scriptPath.includes("/tools/"),
    `${tool.name}: should invoke a script under tools/, got ${lastCall.script}`
  );
}

// Spot-check argv mapping on the base64-carrying tools.
const alertCall = execCalls.find((c) => c.script.includes("alert_rules.py"));
assert(!!alertCall, "check_alert_rules: no dispatch captured");
if (alertCall) {
  const idx = alertCall.args.indexOf("--rules-b64");
  const decoded = JSON.parse(Buffer.from(alertCall.args[idx + 1], "base64").toString("utf-8"));
  assert(
    decoded[0]?.type === "price_below" && decoded[0]?.value === 1450,
    "check_alert_rules: rules must round-trip through --rules-b64"
  );
}
const parseCall = execCalls.find((c) => c.script.includes("import_parser.py"));
assert(!!parseCall, "parse_stock_list: no dispatch captured");
if (parseCall) {
  const idx = parseCall.args.indexOf("--text-b64");
  const decoded = Buffer.from(parseCall.args[idx + 1], "base64").toString("utf-8");
  assert(decoded === "600519,AAPL", "parse_stock_list: text must round-trip through --text-b64");
}

// Spot-check argv mapping for the conditional params: periods>1 forwards
// `--periods N`, save=true appends a bare `--save` (no value).
const finCall = execCalls.find((c) => c.script.includes("stock_data.py") && c.args[0] === "financials");
assert(!!finCall, "get_financials: no dispatch captured");
if (finCall) {
  const idx = finCall.args.indexOf("--periods");
  assert(idx > 0 && finCall.args[idx + 1] === "4", "get_financials: periods=4 must pass --periods 4");
}
const techCall = execCalls.find((c) => c.script.includes("technical.py") && c.args[0] === "analyze");
assert(!!techCall, "get_technical_analysis: no dispatch captured");
if (techCall) {
  const idx = techCall.args.indexOf("--periods");
  assert(
    idx > 0 && techCall.args[idx + 1] === "daily,weekly",
    "get_technical_analysis: periods must pass --periods daily,weekly"
  );
}
const renderCall = execCalls.find((c) => c.script.includes("report_renderer.py") && c.args[0] === "market");
assert(!!renderCall, "render_market_report: no dispatch captured");
if (renderCall) {
  assert(
    renderCall.args[renderCall.args.length - 1] === "--save",
    "render_market_report: save=true must append a bare --save"
  );
}

// New flags and shared value-data CLI dispatch must reach Python unchanged.
assert(!!finCall && finCall.args.includes("--annual"), "get_financials: annual must append --annual");
const ratioCall = execCalls.find(c => c.args[0] === "margin_trading");
assert(!!ratioCall && ratioCall.args.includes("--include-ratio"), "get_margin_trading: ratio flag missing");
const valueCommands = ["valuation_history", "index_valuation", "earnings_calendar", "shareholder_structure", "etf_details", "dividends"];
for (const command of valueCommands) {
  assert(execCalls.some(c => c.script.includes("value_data.py") && c.args[0] === command), `${command}: shared CLI dispatch missing`);
}

// Negative gating: periods=1 / save omitted must not emit the flags.
const finTool = tools.find((t) => t.name === "get_financials");
assert(!!finTool, "get_financials: not registered");
if (finTool) {
  await finTool.execute({ symbol: "600519", periods: 1 }, {});
  const last = execCalls[execCalls.length - 1];
  assert(!last.args.includes("--periods"), "get_financials: periods=1 must not pass --periods");
}
if (finTool) {
  await finTool.execute({symbol: "600519", periods: 0}, {});
  const last = execCalls[execCalls.length - 1];
  const idx = last.args.indexOf("--periods");
  assert(idx >= 0 && last.args[idx+1] === "0", "periods=0 must reach shared CLI validation");
}
const renderTool = tools.find((t) => t.name === "render_market_report");
assert(!!renderTool, "render_market_report: not registered");
if (renderTool) {
  await renderTool.execute({ report: {} }, {});
  const last = execCalls[execCalls.length - 1];
  assert(!last.args.includes("--save"), "render_market_report: save omitted must not pass --save");
}

if (failures === 0) {
  console.log(`  OK: ${tools.length} execute() calls dispatched`);
}

// --- Skills ---------------------------------------------------------------

console.log("Skills registered:");
const skillDirs = readdirSync(join(repoRoot, "skills"), { withFileTypes: true })
  .filter((d) => d.isDirectory())
  .map((d) => d.name)
  .sort();
const skillNames = skills.map((s) => s.name).sort();
assert(
  JSON.stringify(skillNames) === JSON.stringify(skillDirs),
  `skills mismatch: registered=${skillNames.join(",")} dirs=${skillDirs.join(",")}`
);
for (const skill of skills) {
  assert(!!skill.description, `skill ${skill.name}: description empty`);
  assert(skill.content.length > 0, `skill ${skill.name}: content empty`);
  assert(!skill.content.startsWith("---"), `skill ${skill.name}: frontmatter not stripped`);
  assert(
    !!skill.path?.replace(/\\/g, "/").endsWith(`${skill.name}/SKILL.md`),
    `skill ${skill.name}: path should point at its SKILL.md`
  );
}

if (failures === 0) {
  console.log(`  OK: ${skills.length} skills registered`);
}

const hkRankingTool = tools.find(t => t.name === "get_dividends")!;
await hkRankingTool.execute({mode: "ranking", market: "HK"}, {});
const hkRankingArgs = execCalls[execCalls.length-1].args;
assert(hkRankingArgs[hkRankingArgs.indexOf("--market")+1] === "HK", "HK ranking market must reach CLI");
const hkCalendarTool = tools.find(t => t.name === "get_earnings_calendar")!;
await hkCalendarTool.execute({symbol: "0700.HK"}, {});
const hkCalendarArgs = execCalls[execCalls.length-1].args;
assert(hkCalendarArgs[hkCalendarArgs.indexOf("--report-date")+1] === "", "HK calendar must allow omitted report_date");

const equityTool = tools.find(t => t.name === "get_etf_details")!;
await equityTool.execute({symbol: "510300", include_full_holdings: true}, {});
assert(execCalls[execCalls.length-1].args.includes("--include-full-holdings"), "full report flag must reach CLI");
await equityTool.execute({symbol: "510300"}, {});
assert(!execCalls[execCalls.length-1].args.includes("--include-full-holdings"), "full report must be opt-in");


// Disclosure tools forward every option unchanged to the shared Python CLI.
await tools.find(t => t.name === "get_announcements")!.execute({symbol: "600519", category: "inquiry", start_date: "2026-01-01", end_date: "2026-10-01", top: 80}, {});
assert(execCalls[execCalls.length - 1].script.endsWith("value_data.py") && JSON.stringify(execCalls[execCalls.length - 1].args) === JSON.stringify(["announcements", "600519", "--category", "inquiry", "--start-date", "2026-01-01", "--end-date", "2026-10-01", "--top", "80"]), "get_announcements: argv mismatch");
for (const [name, command] of [["calculate_rotation_metrics", "analyze"], ["backtest_rotation_allocation", "backtest"]]) {
  const request = name === "calculate_rotation_metrics" ? {trade_counts: [{symbol: "XLK", buys: 4, wins: 3, streak: 2}]} : {symbols: ["XLK", "XLE"], start_date: "2021-01-01", end_date: "2026-01-01"};
  const tool = tools.find(t => t.name === name)!;
  await tool.execute(request, {});
  const transport = analysisInputCalls.at(-1)!;
  assert(execCalls.at(-1)!.script.endsWith("sector_rotation.py") && execCalls.at(-1)!.args[0] === command, `${name}: shared core action`);
  assert(JSON.stringify(transport.input) === JSON.stringify(request), `${name}: all parameters forwarded`);
  assert(!existsSync(transport.path), `${name}: transport removed`);
}

const nativeTrendRequest = {symbols: ["AAPL", "MSFT"], held_symbols: ["AAPL"], slots: 2};
await tools.find(t => t.name === "analyze_trend_strategy")!.execute(nativeTrendRequest, {});
const nativeTrendInput = analysisInputCalls.at(-1)!;
assert(execCalls.at(-1)!.script.endsWith("trend_strategy.py") && execCalls.at(-1)!.args[0] === "fetch", "monthly_trend: native request command");
assert(JSON.stringify(nativeTrendInput.input) === JSON.stringify(nativeTrendRequest), "monthly_trend: symbols/state reach Python");
assert(!existsSync(nativeTrendInput.path), "monthly_trend: remove internal transport file");
await tools.find(t => t.name === "get_us_holdings")!.execute({cik: "0001067983"}, {});
assert(execCalls[execCalls.length - 1].script.endsWith("sec_edgar.py") && JSON.stringify(execCalls[execCalls.length - 1].args) === JSON.stringify(["holdings", "0001067983"]), "get_us_holdings: argv mismatch");
await tools.find(t => t.name === "get_insider_trades")!.execute({symbol: "AAPL", days: 30, top: 2}, {});
assert(execCalls[execCalls.length - 1].script.endsWith("sec_edgar.py") && JSON.stringify(execCalls[execCalls.length - 1].args) === JSON.stringify(["insider_trades", "AAPL", "--days", "30", "--top", "2"]), "get_insider_trades: argv mismatch");
await tools.find(t => t.name === "get_us_holdings")!.execute({cik: "0000320193", mode: "issuer"}, {});
assert(JSON.stringify(execCalls[execCalls.length - 1].args) === JSON.stringify(["holdings", "0000320193", "--mode", "issuer"]), "issuer mode must reach CLI");


const analysisFixtures = JSON.parse(readFileSync(new URL("./fixtures/stateless_analysis.json", import.meta.url), "utf8")) as Record<string, {command: string; args: Record<string, unknown>}>;
for (const [name, fixture] of Object.entries(analysisFixtures)) {
  await tools.find(t => t.name === name)!.execute(fixture.args, {});
  const captured = analysisInputCalls.at(-1)!;
  assert(JSON.stringify(captured.input) === JSON.stringify(fixture.args), `${name}: input must reach CLI unchanged`);
  assert(!existsSync(captured.path), `${name}: temporary input must be removed`);
  assert(execCalls.at(-1)!.args[0] === fixture.command, `${name}: wrong CLI command`);
}

const evidencePayload = JSON.stringify({price: 100, source: "fixture", fetched_at: "2026-10-14T00:00:00+00:00", data_as_of: null});
mod.__setExecutor(async () => evidencePayload);
const evidenceTool = tools.find(t => t.name === "get_quote")!;
const evidenceResult = await evidenceTool.execute({symbol: "600519"}, {});
assert(evidenceResult === evidencePayload, "quote evidence must pass through unchanged");
assert(evidenceTool.output.render({}, evidenceResult)[0].text === evidencePayload, "render must preserve quote evidence");

const temperaturePayload = readFileSync(join(repoRoot, "tests/fixtures/trend_temperature.json"), "utf8");
mod.__setExecutor(async () => temperaturePayload);
const temperatureTool = tools.find(t => t.name === "get_technical_analysis")!;
const temperatureResult = await temperatureTool.execute({symbol: "TEST"}, {});
assert(temperatureResult === temperaturePayload, "technical analysis must preserve experimental temperature metadata");
assert(temperatureTool.output.render({}, temperatureResult)[0].text === temperaturePayload, "render must preserve temperature metadata");
assert(temperatureTool.description.includes("实验性") && temperatureTool.description.includes("非星球指标") && temperatureTool.description.includes("validation_status=not_validated") && temperatureTool.description.includes("direction") && temperatureTool.description.includes("trend_horizons"), "temperature provenance must reach the model");

mod.__setExecutor(async (_bin, [script, ...args]) => {
  execCalls.push({script, args});
  return "{}";
});
for (const name of ["render_stock_report", "render_market_report"]) {
  const tool = tools.find(t => t.name === name)!;
  for (const final of [false, true]) {
    await tool.execute({report: {}, final}, {});
    assert(execCalls.at(-1)!.args.includes("--final") === final, `${name}: final argv`);
  }
}

// Large Chinese reports travel through a temporary file, not a Windows-limited argv.
mod.__setExecutor(async (_bin, argv) => {
  const [scriptPath, ...rest] = argv;
  if (scriptPath.endsWith("report_renderer.py")) { const path = rest[rest.indexOf("--input") + 1]; analysisInputCalls.push({path, input: JSON.parse(readFileSync(path, "utf8"))}); }
  execCalls.push({ script: scriptPath, args: rest });
  return "{}";
});
const largeReport = {stock_name: "贵州茅台", summary: "长".repeat(16000)};
for (const name of ["render_stock_report", "render_market_report"]) {
  await tools.find(t => t.name === name)!.execute({report: largeReport, final: null, template: null, save: null}, {});
  const transport = analysisInputCalls.at(-1)!;
  const argv = execCalls.at(-1)!.args;
  assert(argv.join(" ").length < 1000 && !argv.includes("--input-b64"), `${name}: report must not be inlined into argv`);
  assert(JSON.stringify(transport.input) === JSON.stringify(largeReport), `${name}: report reaches CLI unchanged`);
  assert(!existsSync(transport.path), `${name}: report transport removed`);
  assert(!argv.includes("--final") && !argv.includes("--save"), `${name}: null flags fall back to defaults`);
}
const stockArgs = execCalls.at(-2)!.args;
assert(stockArgs[stockArgs.indexOf("--template") + 1] === "full", "null template must fall back to full");
await tools.find(t => t.name === "get_kline")!.execute({symbol: "600519", period: null, count: null}, {});
assert(JSON.stringify(execCalls.at(-1)!.args) === JSON.stringify(["kline", "600519", "--period", "daily", "--count", "60"]), "null optional args must use defaults");

const alertItem = (tools.find(t => t.name === "check_alert_rules")!.parameters.rules as any).items.properties;
assert(!!alertItem?.type && !!alertItem?.value, "check_alert_rules: shared rule item schema");

// The real executor turns every failure shape into one JSON error contract.
for (const [code, error] of [
  ['process.stdout.write(JSON.stringify({error: "symbol not found"})); process.exit(2)', "symbol not found"],
  ['process.stdout.write("{}"); process.exit(2)', "Python command failed (exit 2); check interpreter/dependencies"],
  ['process.stdout.write("Traceback: boom")', "Python command returned non-JSON output"],
  ['', "Python command returned no JSON"],
  ['process.stdout.write("x".repeat(33 * 1024 * 1024))', "Python command output exceeded buffer limit"],
] as const) {
  const out = await mod.__defaultExecutor(process.execPath, ["-e", code]);
  assert(JSON.parse(out).error === error, `executor failure must produce ${error}`);
}
assert(await mod.__defaultExecutor(process.execPath, ["-e", 'process.stdout.write("{\\"ok\\":true}")']) === '{"ok":true}', "executor must relay valid JSON");

// Cancellation: exec.signal reaches the Python child for argv and JSON-input tools alike.
{
  const seen: (AbortSignal | undefined)[] = [];
  mod.__setExecutor(async (_bin, _argv, _timeout, signal) => { seen.push(signal); return "{}"; });
  const controller = new AbortController();
  await tools.find(t => t.name === "get_quote")!.execute({symbol: "600519"}, {signal: controller.signal});
  await tools.find(t => t.name === "compare_analysis_snapshots")!.execute({previous: {}, current: {}}, {signal: controller.signal});
  assert(seen.length === 2 && seen.every(s => s === controller.signal), "dsh tools must forward exec.signal to the Python child");
  const started = Date.now();
  const aborted = await mod.__defaultExecutor(process.execPath, ["-e", "setTimeout(() => {}, 20000)"], 60_000, AbortSignal.timeout(200));
  assert(typeof JSON.parse(aborted).error === "string" && Date.now() - started < 10_000, "aborting the signal must stop the child");
}

if (failures > 0) {
  console.error(`\n${failures} check(s) failed`);
  process.exit(1);
}
console.log("\nAll dsh integration checks passed");
