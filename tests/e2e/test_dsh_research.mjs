// Run after build:dsh against the real host: node tests/e2e/test_dsh_research.mjs <host package/root>
// Harness follows upstream agent-preset-registry and persistent runtime acceptance tests.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import { resolve } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
const repo = fileURLToPath(new URL("../../", import.meta.url));
const require = createRequire(resolve(process.argv[2], "probe.cjs"));
const pkg = async n => import(pathToFileURL(require.resolve(n)).href);
const { evaluatePluginCompatibility } = await pkg('@deepseek-ai/dsh-app-boot');
const manifest = JSON.parse(readFileSync(resolve(repo, "dsh/package.json"), "utf8"));
for (const version of ["0.2.2-rc.5", "0.3.0-rc.2", "0.4.0-rc.1", "1.0.0"]) {
  assert.equal(evaluatePluginCompatibility(manifest, {}, version), undefined, version);
}
const { parse } = require("yaml");
const overlay = parse(readFileSync(new URL("../../dsh/research.patch.yml", import.meta.url), "utf8"));
const definitions = overlay.find(row => row.insert).insert;
const fixtures = JSON.parse(readFileSync(new URL("../fixtures/stateless_analysis.json", import.meta.url), "utf8"));
const { Context } = await pkg('@deepseek-ai/cordis');
const { default: Loader } = await pkg('@deepseek-ai/cordis-plugin-loader');
const { default: Group } = await pkg('@deepseek-ai/cordis-plugin-group');
const { defineTool } = await pkg('@deepseek-ai/dsh-tools');
const { SessionId } = await pkg('@deepseek-ai/dsh-session');
const ctx = new Context();
try {
  await ctx.plugin(Loader);
  ctx.loader.builtins.group = Group;
  for (const [name, config] of [
    ['llm', undefined], ['session-store', undefined], ['session-data-persisted', undefined], ['session-projection', undefined],
    ['system-prompt', { personaPrefix: '' }], ['tools', undefined], ['tool-registry-native', undefined],
    ['agent', undefined], ['agent-loop', undefined],
    ['fs-local', undefined], ['working-directory', undefined], ['skill', undefined], ['web', undefined],
    ['subagent', undefined], ['subagent-spawn-in-process', undefined],
    ['agent-preset-registry', overlay.find(row => row.id === 'agent-preset-registry').config],
  ]) {
    const module = await pkg('@deepseek-ai/dsh-' + name);
    await ctx.plugin(module.default ?? module, config);
  }

  // Exercise the actual bundle under preset restrictions, with tools eagerly visible.
  await ctx.plugin(await import(pathToFileURL(resolve(repo, "dsh/dist/index.js")).href), { toolDiscovery: false });
  ctx.tools.register(defineTool({
    name: "host_write", description: "host_write", parameters: {},
    output: { schema: { type: "string" }, render: (_a, value) => [{ type: "text", text: value }] },
    execute: async () => '{}',
  }));
  ctx.loader.builtins.role = await import(pathToFileURL(resolve(repo, "dsh/dist/research-role.js")).href);
  assert.throws(() => ctx.loader.builtins.role.apply(ctx, {role: "unknown"}), /Unknown stock research role/);
  assert.throws(() => ctx.loader.builtins.role.apply(ctx, {role: "fundamentals"}), /scoped context/);
  for (const name of ["persona", "tool-web", "tool-skill", "tool-subagent"])
    ctx.loader.builtins[name] = await pkg("@deepseek-ai/dsh-" + name);
  // dsh-base already registers these globally; preset copies share the same names.
  await ctx.plugin(ctx.loader.builtins["tool-web"]);
  await ctx.plugin(ctx.loader.builtins["tool-skill"]);
  for (const row of definitions.filter(row => row.config?.id?.startsWith("stock-"))) {
    const plugins = row.config.plugins.map(p => ({...p, name: p.id === "stock-role"
      ? "cordis:role" : "cordis:" + p.name.split("/dsh-")[1]}));
    await ctx.plugin({ inject: ['agentPresets'], async* apply(child) {
      yield await child.agentPresets.register({...row.config, plugins});
    } });
  }
  const delegation = definitions.find(row => row.id === "stock-research-subagent");
  if (delegation) await ctx.plugin(ctx.loader.builtins["tool-subagent"], delegation.config);
  const headlessParent = await ctx.agents.create({sessionId: SessionId("headless-parent")});
  assert(ctx.tools.get("stock_research_subagent", headlessParent.agent), "headless parent can delegate without mounting a preset");
  const parentNames = ctx.tools.getAll().map(tool => tool.name).sort();
  const expected = {
    "stock-research": {present: "stock_research_subagent", absent: "undefined_tool"},
    "stock-fundamentals": {present: "get_financials", absent: "run_backtest"},
    "stock-technical": {present: "run_backtest", absent: "get_financials"},
    "stock-events": {present: "get_announcements", absent: "run_backtest"},
  };
  for (const [id, test] of Object.entries(expected)) {
    const handle = await ctx.agents.create({ sessionId: SessionId('proof-' + id),
      setup: async agentCtx => { await ctx.agentPresets.mount(agentCtx, id); },
    });
    const visible = ctx.tools.getAll(handle.agent).map(t => t.name);
    assert(visible.includes(test.present), `${id} required tool`);
    assert(!visible.includes(test.absent), `${id} excludes other role tool`);
    if (id === "stock-technical") {
      assert(visible.includes("evaluate_factor") && !visible.includes("analyze_earnings_revisions"));
      const { ToolStep } = await pkg("@deepseek-ai/dsh-tools/pipeline");
      const { ToolCallId } = await pkg("@deepseek-ai/dsh-llm");
      const { agent } = handle;
      const batch = await ctx.tools.execute({
        calls: [{ type: "tool-call", id: ToolCallId("factor"), name: "evaluate_factor",
          arguments: JSON.stringify(fixtures.evaluate_factor.args) }],
        agent, toolStep: ToolStep.capture(ctx.tools, agent), signal: new AbortController().signal,
      });
      const { result } = batch.results[0];
      assert.equal(result.isError, false, JSON.stringify(result));
      const report = JSON.parse(result.value);
      assert.equal(report.rank_ic_samples, 1);
      assert(Math.abs(report.mean_rank_ic - 1) < 1e-10);
      console.log("PASS dsh technical preset -> evaluate_factor -> Python -> RankIC");
    }
    if (id === "stock-fundamentals") assert(visible.includes("analyze_earnings_revisions") && !visible.includes("evaluate_factor"));
    if (id === "stock-events") assert(visible.includes("get_dividends"), "event-driven dividend calendar workflow is available");
    if (id !== "stock-research") {
      assert(!visible.includes("render_stock_report") && !visible.includes("host_write") && !visible.includes("stock_research_subagent"), `${id} cannot deliver or write`);
      assert(visible.includes("web_search") && visible.includes("web_fetch") && visible.includes("skill"), `${id} retains scoped evidence and methodology tools: ${visible.join(",")}`);
    }
  }
  assert.deepEqual(ctx.tools.getAll().map(t => t.name).sort(), parentNames);
  console.log('PASS real Cordis/tools/preset scoped restriction, parent unchanged');
} finally { await ctx.fiber.dispose(); }

// Published runtime proof adapted from ptc-runtime-node/tests/persistent-built.e2e.ts.
const rt = new Context();
try {
  for (const name of ['session-data-persisted', 'session-projection', 'fs-local', 'subprocess-local', 'sandbox-local', 'sandbox-policy'])
    await rt.plugin((await pkg('@deepseek-ai/dsh-' + name)).default);
  await rt.plugin((await pkg('@deepseek-ai/dsh-ptc-runtime-node')).default,
    overlay.find(row => row.id === 'ptc-runtime').config);
  await rt.plugin((await pkg('@deepseek-ai/dsh-system-prompt')).default);
  await rt.plugin((await pkg('@deepseek-ai/dsh-tools')).default);
  await rt.plugin((await pkg('@deepseek-ai/dsh-agent')).default);
  await rt.plugin((await pkg('@deepseek-ai/dsh-skill')).default);
  await rt.plugin(await import(pathToFileURL(resolve(repo, "dsh/dist/index.js")).href));
  for (const name of ['tool-registry-native', 'tool-registry-ptc']) {
    if (!overlay.find(row => row.id === name)?.disabled) await rt.plugin(await pkg('@deepseek-ai/dsh-' + name));
  }
  assert.deepEqual(rt.tools.getAll().map(tool => tool.name), ['run_code']);
  const agent = { id: SessionId('ptc-proof'), session: { id: SessionId('ptc-proof') } };
  await rt.agents.register(agent);
  const { ToolStep } = await pkg('@deepseek-ai/dsh-tools/pipeline');
  const prompt = await rt.systemPrompt.assemble({scope: agent, toolStep: ToolStep.capture(rt.tools, agent)});
  const sdk = prompt.sections.map(section => section.text).join('\n');
  assert.match(sdk, /get_quote:/);
  assert.doesNotMatch(sdk, /stock_tool_search:/);
  const stateOwner = {};
  const run = program => rt.ptcRuntime.run(rt.ptcRuntime.resolve({ program, bindings: [], stateOwner }));
  const first = await run('let count: number = 40; const path = await import("node:path");');
  assert.equal(first.error, undefined, JSON.stringify(first));
  const second = await run('count += 2; console.log(path.basename("/a/b")); count');
  assert.equal(second.error, undefined, JSON.stringify(second));
  assert.equal(second.value, 42);
  assert.deepEqual(second.output, [{ type: 'text', text: 'b\n' }]);
  await rt.ptcRuntime.release(stateOwner);
  const fresh = await run('typeof count');
  assert.equal(fresh.value, 'undefined');
  console.log('PASS actual persistent PTC variables/import reuse and explicit release');
} finally { await rt.fiber.dispose(); }
