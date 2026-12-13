import assert from "node:assert/strict";
import { Context } from "@deepseek-ai/cordis";
import AgentRegistry, { type Agent } from "@deepseek-ai/dsh-agent";
import SkillRegistry from "@deepseek-ai/dsh-skill";
import { createScope } from "@deepseek-ai/dsh-scope";
import SystemPrompt from "@deepseek-ai/dsh-system-prompt";
import ToolRuntime, { defineTool } from "@deepseek-ai/dsh-tools";
import * as NativeRegistry from "@deepseek-ai/dsh-tool-registry-native";
import SessionData from "@deepseek-ai/dsh-session-data-persisted";
import SessionProjection from "@deepseek-ai/dsh-session-projection";
import { ToolStep } from "@deepseek-ai/dsh-tools/pipeline";
import { ToolCallId } from "@deepseek-ai/dsh-llm";
import * as stockPlugin from "../dsh/index.js";

async function setup() {
  const ctx = new Context();
  await ctx.plugin(SessionData);
  await ctx.plugin(SessionProjection);
  await ctx.plugin(AgentRegistry);
  await ctx.plugin(SystemPrompt);
  await ctx.plugin(ToolRuntime);
  await ctx.plugin(NativeRegistry);
  await ctx.plugin(SkillRegistry);
  return ctx;
}

const ctx = await setup();
const plugin = await ctx.plugin(stockPlugin);
try {
  ctx.tools.register(defineTool({
    name: "other_plugin", description: "Unrelated tool", parameters: {},
    output: {schema: {type: "string"}, render: (_args, value) => [{type: "text", text: value}]},
    async execute() { return "other"; },
  }));
  const first = {id: "first", session: {id: "first"}} as Agent;
  const second = {id: "second", session: {id: "second"}} as Agent;
  let scopeOwner = ctx;
  await ctx.plugin({name: "discovery-test-scopes", inject: ["tools"], apply(inner: Context) { scopeOwner = inner; }});
  const firstScope = createScope(scopeOwner, first);
  const secondScope = createScope(scopeOwner, second);
  await ctx.agents.register(first);
  const step = (scope: object) => ToolStep.capture(ctx.tools, scope as Agent);
  const call = async (scope: object, name: string, args: object) => {
    const batch = await ctx.tools.execute({calls: [{type: "tool-call", id: ToolCallId(name), name, arguments: JSON.stringify(args)}],
      agent: scope as Agent, toolStep: step(scope), signal: new AbortController().signal});
    return batch.results[0].result;
  };
  const names = async (scope: object) =>
    (await ctx.systemPrompt.assemble({scope, toolStep: step(scope)})).tools.map(tool => tool.name);
  const search = async (scope: object, query: string, limit = 5) => {
    const result = await call(scope, "stock_tool_search", {query, limit});
    assert.equal(result.isError, false, JSON.stringify(result));
    return JSON.parse(String(result.value));
  };

  assert.deepEqual(await names(first), ["other_plugin", "stock_tool_search"]);
  const disabledAtStartup = secondScope.ctx.tools.restrict({deny: ["stock_tool_search"]});
  await ctx.agents.register(second);
  assert((await names(second)).includes("get_quote"), "unavailable search at startup keeps stock tools exposed");
  disabledAtStartup();
  assert.deepEqual(await names(second), ["other_plugin", "stock_tool_search"]);
  assert.equal((await call(first, "get_market_capabilities", {market: "HK"})).isError, true,
    "a guessed tool name cannot be executed before discovery");
  const beforeSearch = step(first);
  const found = await search(first, "get_quote", 1);
  assert.equal(found.loaded[0].name, "get_quote");
  assert.deepEqual(beforeSearch.declarations.map(t => t.name).sort(), ["other_plugin", "stock_tool_search"]);
  assert.deepEqual((await names(first)).sort(), ["get_quote", "other_plugin", "stock_tool_search"]);
  const revoke = firstScope.ctx.tools.restrict({deny: ["get_quote"]});
  assert(!(await names(first)).includes("get_quote"));
  revoke();
  assert.equal((await search(first, "stock quote", 1)).loaded[0].name, "get_quote", "a general stock keyword must not bury the requested quote capability");
  assert((await search(first, "股票回测")).loaded.some((tool: {name: string}) => tool.name === "run_backtest"), "Chinese capability terms must outrank generic stock characters");
  assert.equal((await search(first, "股票回测", 1)).loaded[0].name, "run_backtest", "generic backtest query must prefer the canonical tool");
  assert((await names(first)).includes("get_quote"));
  assert(!(await names(second)).includes("get_quote"), "loading must remain agent-local");

  firstScope.ctx.tools.restrict({deny: ["get_financials"]});
  const financials = await search(first, "财务");
  assert(!financials.loaded.some((tool: {name: string}) => tool.name === "get_financials"), "search cannot bypass permission restrictions");
  assert(!ctx.tools.get("get_financials", first));
  const chinese = await search(second, "财务");
  assert(chinese.loaded.some((tool: {name: string}) => tool.name === "get_financials"), "Chinese descriptions must be searchable");
  await search(second, "get_market_capabilities", 1);
  assert((await names(second)).includes("get_market_capabilities"));
  assert((await names(second)).includes("get_financials"), "a new search keeps earlier matches");
  const capabilities = await call(second, "get_market_capabilities", {market: "HK"});
  assert.equal(capabilities.isError, false);
  assert.equal(JSON.parse(String(capabilities.value)).market, "HK", "a discovered tool must execute the real Python CLI");
  assert.deepEqual((await search(first, "nonexistent_zzzzz")).loaded, []);
  assert.equal(typeof (await search(first, "get_quote", 0)).error, "string");

  const blockSearch = firstScope.ctx.tools.restrict({deny: ["stock_tool_search"]});
  const fallback = await names(first);
  assert(fallback.includes("run_backtest"), "disabled search must restore the stock catalog");
  assert(!fallback.includes("get_financials"), "fallback must preserve permission restrictions");
  blockSearch();
  assert(!(await names(first)).includes("get_quote"), "re-enabled discovery starts with an empty loaded set");
  await firstScope.dispose();
  await secondScope.dispose();
} finally {
  await plugin.dispose();
  await ctx.fiber.dispose();
}

const eager = await setup();
await eager.plugin(stockPlugin, {toolDiscovery: false});
try {
  assert.equal(eager.tools.getAll().length, 77);
  assert.equal(eager.tools.get("stock_tool_search"), undefined);
  assert.equal((await eager.systemPrompt.assemble({scope: {}})).tools.length, 77);
} finally { await eager.fiber.dispose(); }
console.log("dsh discovery: scoped loading, Chinese search, permissions, fallback, and real Python round-trip passed");
