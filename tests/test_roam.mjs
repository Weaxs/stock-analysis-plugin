// Exercise the installed bundle shape with a minimal Roam host, no providers or user profile.
import assert from "node:assert/strict";
import { build } from "esbuild";
import { execFileSync } from "node:child_process";
import { createRequire } from "node:module";
import { mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { runInNewContext } from "node:vm";

const dir = mkdtempSync(join(tmpdir(), "roam-dashboard-"));
const require = createRequire(import.meta.url);
const file = join(dir, "watchlist.json");
const market = {};
const sdk = {
  untilAborted: () => new Promise(() => {}),
  defineFacet: fn => fn, admitOwner: Symbol("owner"), BACKGROUND_CONTEXT: {},
  withAbortSignal: signal => ({ abortSignal: signal }),
  appView: (_, view) => { component = view.component; }, useHeld: () => ({ kind: "ready", held: { plain } }),
};
const modules = {
  "@earendil-works/pi-roam/v1": sdk, "@earendil-works/pi-roam/v1/web": sdk,
  "@earendil-works/pi-roam/v1/server": sdk,
  "./plugin.ts": { Market: market, stock: { messages: () => ({ message() {} }), app() {} } },
  "./dashboard.js": { mount: (_, fetch) => { request = fetch; } },
};
let plain, request, component;
async function facet(entry) {
  const result = await build({ entryPoints: [join(dir, entry)], tsconfigRaw: {}, format: "cjs", write: false });
  const module = {};
  runInNewContext(result.outputFiles[0].text, {
    module, require: name => modules[name] ?? require(name), URL, AbortController,
    process: { on() {}, env: { STOCK_WATCHLIST_FILE: file } },
    React: { createElement: (_, props) => props }, Response,
  });
  return module.exports.default;
}

try {
  execFileSync(process.execPath, ["roam/build.mjs", dir]);
  writeFileSync(file, JSON.stringify({ version: 1, symbols: ["AAPL"] }));
  const server = await facet("server.ts");
  server({ serve(contract, implement, options) {
    assert.equal(contract, market);
    assert.equal(options.admit, sdk.admitOwner);
    plain = implement({}, {}, {}, { onLive() {} });
  } });
  const web = await facet("web.tsx");
  web({}, { contribute() {} });
  component().onLoad({ currentTarget: {} });
  const response = await request("./api/watchlist", {});
  assert.deepEqual(await response.json(), { symbols: ["AAPL"] });
  const invalid = await request("./api/snapshot?region=invalid", {});
  assert.equal(invalid.status, 400);
  const badWrite = await request("./api/watchlist", { method: "POST", body: "{}" });
  assert.equal(badWrite.status, 400);

  let signal;
  plain = { request: async (_, ctx) => {
    signal = ctx.abortSignal;
    return JSON.stringify({ status: 200, value: {} });
  } };
  component().onLoad({ currentTarget: {} });
  const controller = new AbortController();
  await request("./api/snapshot", { signal: controller.signal });
  controller.abort();
  assert.equal(signal?.aborted, true, "the page timeout must reach Roam RPC");
} finally {
  rmSync(dir, { recursive: true, force: true });
}
