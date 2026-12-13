import type { Context } from "@deepseek-ai/cordis";
import type { Agent } from "@deepseek-ai/dsh-agent";
import type { AgentToolRegistry } from "@deepseek-ai/dsh-tools/pipeline";
import { defineTool, type ToolDefinition } from "@deepseek-ai/dsh-tools";
import type {} from "@deepseek-ai/dsh-system-prompt";

const SEARCH = "stock_tool_search";

export function registerStockTools(ctx: Context, tools: ToolDefinition[], enabled: boolean) {
  if (enabled && typeof ctx.tools.include === "function" && typeof ctx.tools.getAll === "function") {
    return registerAgentTools(ctx, tools);
  }
  if (enabled && "resolve" in ctx.tools && typeof ctx.tools.resolve === "function" && !ctx.tools.get(SEARCH)) {
    return registerLegacyTools(ctx, tools);
  }
  for (const tool of tools) ctx.tools.register(tool);
}

// During startup and teardown the host may have no root registry selected.
function lookup(ctx: Context, name: string, agent?: Agent) {
  try {
    return ctx.tools.get(name, agent);
  } catch (error) {
    if (error instanceof Error && error.name === "ToolRegistryUnavailableError") return undefined;
    throw error;
  }
}

async function registerAgentTools(ctx: Context, tools: ToolDefinition[]) {
  if (lookup(ctx, SEARCH)) {
    for (const tool of tools) ctx.tools.register(tool);
    return;
  }
  // Older dsh releases do not export the registry class.
  const { AgentToolRegistry } = await import("@deepseek-ai/dsh-tools/pipeline");
  const registry = new AgentToolRegistry();
  for (const tool of tools) registry.register(tool);
  const loaded = installSearch(ctx, tools, registry);
  ctx.tools.include(registry);

  // A preset may allow stock tools but deny search. The host still enforces
  // its mask on the included registry. Reset discovery when search returns.
  const all = tools.map(tool => tool.name);
  const refresh = (agent: Agent) => {
    // PTC binds registrations inside run_code. Keep the search entry out
    // of that SDK even when the PTC root is mounted after this plugin.
    registry.set(agent, [SEARCH, ...(loaded.get(agent) ?? [])]);
    if (!lookup(ctx, SEARCH, agent)) {
      loaded.delete(agent);
      registry.set(agent, all);
    }
  };
  ctx.inject(["agents"], inner => {
    const refreshAll = () => inner.agents.list().forEach(refresh);
    inner.on("agent/created", ({agent}) => { refresh(agent); return undefined; });
    inner.on("tools/change", refreshAll);
    refreshAll();
  });
}

function registerLegacyTools(ctx: Context, tools: ToolDefinition[]) {
  type LegacyOptions = {when: (context: {agent: Agent}) => boolean};
  const legacy: {register(tool: ToolDefinition, options: LegacyOptions): void} = ctx.tools;
  const loaded = installSearch(ctx, tools);
  const ptc = new WeakSet<object>();
  // `when` runs before assembly in a step, so PTC detection applies from the next step.
  ctx.on("system-prompt/assemble", async (_assembly, context, next) => {
    const result = await next();
    if (context.scope) {
      if (result.sections.some(section => section.name === "tools:sdk")) ptc.add(context.scope);
      else ptc.delete(context.scope);
    }
    return result;
  });

  const active = (agent: Agent, name: string) => {
    if (ctx.tools.get(SEARCH, agent) && !ptc.has(agent)) return loaded.get(agent)?.has(name) ?? false;
    loaded.delete(agent);
    return true;
  };
  for (const tool of tools) legacy.register(tool, {when: ({agent}) => active(agent, tool.name)});
}

function installSearch(ctx: Context, tools: ToolDefinition[], registry?: AgentToolRegistry) {
  const loaded = new WeakMap<Agent, Set<string>>();
  const search = defineTool({
    name: SEARCH,
    description: "搜索并加载股票分析工具；支持中文、英文关键词或确切工具名，如财务、get_quote、run_backtest。匹配工具将在下一次模型请求提供完整参数，可按原名直接调用。不会执行分析或扩大权限。",
    parameters: {
      query: {type: "string", required: true, description: "工具名称或功能关键词"},
      limit: {type: "integer", description: "最多加载数量，默认5，范围1到20"},
    },
    output: {schema: {type: "string"}, render: (_args, value) => [{type: "text", text: value}]},
    async execute({query, limit = 5}, exec) {
      const needle = query.trim().toLowerCase();
      const tokens = needle.match(/[a-z0-9_]+|\p{Script=Han}/gu) ?? [];
      const bigrams = (needle.match(/\p{Script=Han}+/gu) ?? [])
        .flatMap(text => [...text].slice(0, -1).map((_, index) => text.slice(index, index + 2)));
      const terms = [...new Set([...tokens, ...bigrams])];
      if (!terms.length || !Number.isInteger(limit) || limit < 1 || limit > 20) {
        return JSON.stringify({error: "query must contain searchable text and limit must be an integer from 1 to 20"});
      }
      if (!exec.agent) return JSON.stringify({error: "Tool discovery is unavailable for this agent; use its directly exposed tools"});
      const agent = exec.agent;
      const candidates = tools
        .filter(({name}) => registry !== undefined || ctx.tools.get(name, agent))
        .map(({name, description}) => ({tool: {name, description}, text: `${name} ${description}`.toLowerCase()}));
      // Generic stock terms should not outrank the specific capability being searched.
      const weights = terms.map(term => 1 / (1 + candidates.filter(({text}) => text.includes(term)).length));
      const matches = candidates
        .map(({tool, text}) => {
          const score = (tool.name === needle ? 1000 : 0) + (text.includes(needle) ? 10 : 0)
            + terms.reduce((sum, term, index) => sum + weights[index]
              * (tool.name.includes(term) ? 3 : text.includes(term) ? 1 : 0), 0);
          return {tool, score};
        })
        .filter(match => match.score > 0)
        .sort((a, b) => b.score - a.score || a.tool.name.length - b.tool.name.length || a.tool.name.localeCompare(b.tool.name));
      const set = new Set(loaded.get(agent));
      const found = [];
      try {
        for (const {tool} of matches) {
          if (registry) {
            // A hidden tool cannot be resolved. Probe one match synchronously
            // through the host's scoped restrictions before reporting it.
            registry.set(agent, [SEARCH, ...set, tool.name]);
            if (ctx.tools.get(tool.name, agent) !== registry.get(tool.name)) continue;
          }
          set.add(tool.name);
          found.push(tool);
          if (found.length === limit) break;
        }
        loaded.set(agent, set);
      } finally {
        registry?.set(agent, [SEARCH, ...(loaded.get(agent) ?? [])]);
      }
      return JSON.stringify({loaded: found});
    },
  });
  (registry ?? ctx.tools).register(search);
  return loaded;
}
