import TOOL_DISPATCH from "../tools/tool_dispatch.json" with { type: "json" };
import TOOL_SCHEMAS from "../tools/tool_schemas.json" with { type: "json" };
import { withJsonInput } from "./json-input.mjs";

export { TOOL_SCHEMAS };

// Shared host -> CLI mapping driven by tools/tool_dispatch.json (shared with hermes/tools.py).
// `input` tools ship their JSON through a temp file (argv limits on Windows).
function expandTokens(tokens, p, inputPath, out) {
  for (const token of tokens) {
    if (typeof token === "string") {
      out.push(token);
      continue;
    }
    if ("pos" in token) {
      const raw = p[token.pos];
      const useDefault = token.default_if_empty ? !raw : raw == null;
      const value = useDefault && "default" in token ? token.default : raw;
      out.push(String(value));
      continue;
    }
    if ("opt_pos" in token) {
      if (p[token.opt_pos]) out.push(String(p[token.opt_pos]));
      continue;
    }
    if ("switch" in token) {
      if (p[token.param]) out.push(token.switch);
      continue;
    }
    if ("if_truthy" in token) {
      expandTokens(p[token.if_truthy] ? token.then : token.else, p, inputPath, out);
      continue;
    }
    if ("flag" in token) {
      if (token.input_path) {
        out.push(token.flag, inputPath);
        continue;
      }
      if ("b64_json" in token) {
        const b64 = Buffer.from(JSON.stringify(p[token.b64_json]), "utf-8").toString("base64");
        out.push(token.flag, b64);
        continue;
      }
      if ("b64_str" in token) {
        const b64 = Buffer.from(String(p[token.b64_str]), "utf-8").toString("base64");
        out.push(token.flag, b64);
        continue;
      }
      const raw = p[token.param];
      if (token.when === "truthy") {
        if (raw) out.push(token.flag, String(raw));
        continue;
      }
      if (token.when === "defined") {
        if (raw != null) out.push(token.flag, String(raw));
        continue;
      }
      if (token.when === "neq") {
        if (raw != null && raw !== token.neq) out.push(token.flag, String(raw));
        continue;
      }
      const value = raw ?? token.default;
      out.push(token.flag, token.int ? BigInt(value).toString() : String(value));
    }
  }
}

function validateArgs(tokens, p) {
  for (const token of tokens) {
    if (typeof token !== "object" || token === null) continue;
    if ("if_truthy" in token) {
      const err = validateArgs(p[token.if_truthy] ? token.then : token.else, p);
      if (err) return err;
      continue;
    }
    if (token.int) {
      const value = p[token.param] ?? token.default;
      if (!Number.isInteger(value)) return `${token.param} must be an integer`;
    }
  }
  return null;
}

export const TOOL_CALLS = Object.fromEntries(
  Object.entries(TOOL_DISPATCH).map(([name, spec]) => {
    const entry = {
      script: spec.script,
      argv: (p, path) => {
        const out = [];
        expandTokens(spec.args, p, path, out);
        return out;
      },
    };
    if (spec.input === "self") entry.input = (p) => p;
    else if (spec.input === "report") entry.input = (p) => p.report;
    return [name, entry];
  }),
);

/** Run one tool call; `run(script, argv)` resolves to the CLI's JSON text. */
export function callTool(name, args, run) {
  const spec = TOOL_DISPATCH[name];
  const invalid = validateArgs(spec.args, args);
  if (invalid) return Promise.resolve(JSON.stringify({ error: invalid }));
  const { script, argv, input } = TOOL_CALLS[name];
  return input ? withJsonInput(input(args), (path) => run(script, argv(args, path))) : run(script, argv(args));
}
