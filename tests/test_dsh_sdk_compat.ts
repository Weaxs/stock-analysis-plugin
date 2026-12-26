import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { readdirSync, readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { createJiti } from "jiti";
import { Check } from "typebox/value";
import { validateJsonSchemaValue, type JsonSchemaNode } from "@deepseek-ai/dsh-tools";
import { resolvePython } from "../scripts/venv-python.mjs";
import { rotationRequests } from "./fixtures/rotation";

const here = dirname(fileURLToPath(import.meta.url));
const tools: { name: string; parameters: JsonSchemaNode }[] = [];
const skills: unknown[] = [];
const plugin = (await createJiti(fileURLToPath(import.meta.url)).import("../dsh/index.ts")) as {
  apply: (ctx: unknown) => void;
};
plugin.apply({
  tools: { register: (tool: { name: string; parameters: JsonSchemaNode }) => tools.push(tool) },
  skills: { register: (skill: unknown) => skills.push(skill) },
});

// Compare the actual public schemas exposed by all four hosts, not their source DSLs.
type RegisteredTool = { name: string; parameters: Record<string, unknown> };
const piTools: RegisteredTool[] = [];
const pi = (await createJiti(fileURLToPath(import.meta.url)).import("../pi/index.ts")) as {
  default: (host: unknown) => void;
};
pi.default({
  registerTool: (tool: RegisteredTool) => piTools.push(tool),
  on() {},
  exec: async () => ({ stdout: "{}" }),
});

let capturedOpenClaw: { register: (api: unknown) => void } | null = null;
(globalThis as any).__OPENCLAW_TEST__ = {
  fakeSdk: {
    definePluginEntry(config: typeof capturedOpenClaw) {
      capturedOpenClaw = config;
      return config;
    },
  },
};
const openClawJiti = createJiti(fileURLToPath(import.meta.url), {
  alias: { "openclaw/plugin-sdk/plugin-entry": join(here, "_stubs/openclaw-sdk.ts") },
});
await openClawJiti.import("../openclaw/index.ts");
const openClawTools: RegisteredTool[] = [];
const openClawEntry = capturedOpenClaw as { register: (api: unknown) => void } | null;
assert(openClawEntry);
openClawEntry.register({
  rootDir: join(here, ".."),
  registerTool: (tool: RegisteredTool) => openClawTools.push(tool),
});

const hermes = spawnSync(
  resolvePython(join(here, "..")),
  ["-c", "import json; from hermes.schemas import TOOL_SCHEMAS; print(json.dumps(TOOL_SCHEMAS))"],
  { cwd: join(here, ".."), encoding: "utf8" },
);
assert.equal(hermes.status, 0, hermes.stderr);
const hermesTools = JSON.parse(hermes.stdout) as RegisteredTool[];
const hostTools: Record<string, Record<string, RegisteredTool>> = Object.fromEntries(
  Object.entries({ pi: piTools, openclaw: openClawTools, dsh: tools as unknown as RegisteredTool[], hermes: hermesTools }).map(
    ([host, registered]) => [host, Object.fromEntries(registered.map(tool => [tool.name, tool]))],
  ),
);

const canonical = JSON.parse(readFileSync(join(here, "../openclaw/openclaw.plugin.json"), "utf8")) as {
  contracts: { tools: string[] };
};
assert.deepEqual(tools.map((tool) => tool.name).sort(), canonical.contracts.tools.sort());
assert.equal(skills.length, readdirSync(join(here, "../skills"), { withFileTypes: true }).filter((d) => d.isDirectory()).length);

const fixtures = JSON.parse(readFileSync(join(here, "fixtures/stateless_analysis.json"), "utf8")) as Record<string, {args: Record<string, unknown>}>;
for (const [name, fixture] of Object.entries(fixtures)) {
  assert.deepEqual(validateJsonSchemaValue(tools.find(t => t.name === name)!.parameters, fixture.args), [], name);
}

const closedInputs: Record<string, Record<string, unknown>> = {
  ...Object.fromEntries(Object.entries(fixtures).map(([name, fixture]) => [name, fixture.args])),
  ...rotationRequests,
  analyze_trend_strategy: { symbols: ["AAPL", "MSFT"] },
};
const researchInputs: [string, Record<string, unknown>][] = [
  ["compare_stocks", {
    listing_premium: {
      symbol:"A", reference:"H", currency:"CNY", reference_currency:"HKD", source:"fixture", max_age_hours:1,
      prices:[{at:"2026-03-20T07:00:00Z",price:10,ratio:1}],
      reference_prices:[{at:"2026-03-20T07:00:00Z",price:11}],
      fx:[{at:"2026-03-20T07:00:00Z",rate:0.9}],
    },
  }],
  ["analyze_disclosure_changes", {
    supply_chain: {
      symbol:"A", period:"2025", currency:"CNY", cost:10, revenue:20,
      links:[{party:"supplier",direction:"upstream",source:"report",evidence:"materials",amount:5,shock:0.1,pass_through:0.5}],
    },
    shareholder_return: {
      source: "Annual report", currency: "USD", opening_issued: 10, closing_issued: 10,
      opening_treasury: 0, closing_treasury: 0, incentive_new: 0, incentive_treasury: 0,
      issued: 0, repurchased: 0, cancelled: 0, dividends: 0, buyback_cash: 0,
      common_income: 100, weighted_shares: 10, reported_eps: 10,
    },
    liquidity: {
      source: "Note", currency: "USD", as_of: "2025-01-01", opening_cash: 10, delay_days: 2, financing_cut: 1,
      flows: [{ date: "2025-01-02", receipts: 20, due: 22, financing: 0 }],
    },
  }],
  ["attribute_portfolio_return", {
    decision_review: {
      symbol: "XYZ", entry_date: "2025-01-02", dca_interval: 1,
      prices: ["2025-01-02", "2025-01-03"].map(date => ({ date, high: 5, low: 3, close: 4 })),
    },
    dividend_income: {
      currency: "USD", start_month: "2025-01", months: 1, monthly_target: 1,
      payments: [{ symbol: "XYZ", currency: "USD", shares: 1, per_share: 1, tax_rate: 0, fx: 1,
        source: "IR", status: "announced", ex_date: "2025-01-02", payment_date: "2025-01-03" }],
    },
  }],
];
for (const [name, args] of [...Object.entries(closedInputs), ...researchInputs]) {
  for (const [host, registered] of Object.entries(hostTools)) {
    const schema = registered[name].parameters;
    if (host === "dsh") {
      assert.deepEqual(validateJsonSchemaValue(schema as JsonSchemaNode, args), [], `${host} ${name} valid input`);
      assert(
        validateJsonSchemaValue(schema as JsonSchemaNode, { ...args, unexpected: true }).length > 0,
        `${host} ${name} must reject an unknown root property`,
      );
    } else {
      assert.equal(Check(schema, args), true, `${host} ${name} valid input`);
      assert.equal(Check(schema, { ...args, unexpected: true }), false, `${host} ${name} unknown root property`);
    }
  }
}

for (const host of ["openclaw", "dsh", "hermes"]) {
  assert.deepEqual(
    hostTools[host].analyze_trend_strategy.parameters,
    hostTools.pi.analyze_trend_strategy.parameters,
    `${host} analyze_trend_strategy schema must match Pi`,
  );
}

const comparison = tools.find(t => t.name === "compare_stocks")!;
assert.deepEqual(validateJsonSchemaValue(comparison.parameters, {
  companies: [{symbol: "AAPL", period: "2025", metrics: [{name: "roe", value: null, unit: "percent", basis: "annual"}]}],
}), [], "nullable nested metrics must compile in the actual dsh SDK");
assert(validateJsonSchemaValue(comparison.parameters, {companies: [{symbol: "AAPL"}]}).length > 0);

await import("./test_dsh_discovery.js");
