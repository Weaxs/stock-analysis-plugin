// Exercise the installed bundle shape with a minimal Roam host, no providers or user profile.
import assert from "node:assert/strict";
import { build } from "esbuild";
import { execFileSync } from "node:child_process";
import { EventEmitter } from "node:events";
import { createRequire } from "node:module";
import { mkdirSync, mkdtempSync, readFileSync, realpathSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { runInNewContext } from "node:vm";

const dir = mkdtempSync(join(tmpdir(), "roam-dashboard-"));
const dist = join(dir, "pi/roam/dist");
const require = createRequire(import.meta.url);
const file = join(dir, "watchlist.json");
const market = {};
const sdk = {
  untilAborted: () => new Promise(() => {}),
  defineFacet: fn => fn, admitOwner: Symbol("owner"), BACKGROUND_CONTEXT: {},
  withAbortSignal: signal => ({ abortSignal: signal }),
  appView: (_, view) => { component = view.component; }, useHeld: () => ({ kind: "ready", held: { plain } }),
};
const children = [];
const modules = {
  "node:os": { ...require("node:os"), homedir: () => dir },
  "node:child_process": {
    spawn(_python, args) {
      assert.ok(args[0].startsWith(join(realpathSync(dir), "tools", "/")));
      const child = Object.assign(new EventEmitter(), { pid: children.length + 1, stdout: new EventEmitter() });
      children.push(child);
      return child;
    },
  },
  "@earendil-works/chord/plugins": { pluginFile: name => join(dist, name) },
  "@earendil-works/pi-roam/v1": sdk, "@earendil-works/pi-roam/v1/web": sdk,
  "@earendil-works/pi-roam/v1/server": sdk,
  "./plugin.ts": { Market: market, stock: { messages: () => ({ message() {} }), app() {} } },
  "./dashboard.js": { mount: (_, fetch) => { request = fetch; } },
};
let plain, request, component;
async function facet(entry, env = { STOCK_WATCHLIST_FILE: file }) {
  const result = await build({ entryPoints: [join(dist, entry)], tsconfigRaw: {}, format: "cjs", write: false });
  const module = {};
  runInNewContext(result.outputFiles[0].text, {
    module, require: name => modules[name] ?? require(name), URL, AbortController,
    AbortSignal, Buffer, setTimeout, clearTimeout,
    process: { on() {}, kill(pid) { children[-pid - 1].killed = true; children[-pid - 1].emit("close", null); }, env },
    React: { createElement: (_, props) => props }, Response,
  });
  return module.exports.default;
}

try {
  execFileSync(process.execPath, ["pi/roam/build.mjs", dist]);
  const pkg = JSON.parse(readFileSync("package.json", "utf8"));
  assert.deepEqual(pkg.chord.plugins, ["pi/roam/dist"]);
  assert.equal(JSON.parse(readFileSync(join(dist, "plugin.json"), "utf8")).version, pkg.version);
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

  // Fill the four worker slots, then abort both queued and running searches.
  const controllers = Array.from({ length: 5 }, () => new AbortController());
  const searches = controllers.map(({ signal }) => request("./api/search?q=AAPL", { signal }));
  assert.equal(children.length, 4);
  controllers[4].abort();
  controllers[0].abort();
  assert.equal(children[0].killed, true, "aborted process must close");
  for (const child of children.slice(1)) child.emit("close", 0);
  const results = await Promise.all(searches);
  assert.equal(results[0].status, 499);
  assert.equal(results[4].status, 499);
  assert.equal(children.length, 4, "cancelled queued search must never spawn");

  const post = (body, signal) => request("./api/watchlist", { method: "POST", body, signal });
  const malformed = await post("{");
  assert.equal(malformed.status, 400);
  assert.match((await malformed.json()).error, /JSON/);
  const controller = new AbortController();
  mkdirSync(file + ".lock");
  const pending = post(JSON.stringify({ op: "remove", symbols: ["AAPL"] }), controller.signal);
  await new Promise(resolve => setTimeout(resolve, 5));
  controller.abort();
  rmSync(file + ".lock", { recursive: true });
  assert.equal((await pending).status, 499);
  assert.deepEqual(await (await request("./api/watchlist", {})).json(), { symbols: ["AAPL"] });
  writeFileSync(file, "{");
  const corrupt = await request("./api/watchlist", {});
  assert.equal(corrupt.status, 500);
  assert.match((await corrupt.json()).error, /自选股文件已损坏/);

  // Use the default Roam path and stop its background refresh after the write.
  const lifetime = Promise.withResolvers();
  sdk.untilAborted = () => lifetime.promise;
  const defaultServer = await facet("server.ts", {});
  defaultServer({ serve(_contract, implement) {
    plain = implement({}, {}, {}, { onLive(start) { start({}); } });
  } });
  try {
    component().onLoad({ currentTarget: {} });
    const added = await post(JSON.stringify({ op: "add", symbols: ["MSFT"] }));
    assert.equal(added.status, 200);
    const saved = join(dir, ".pi", "stock-analysis", "watchlist.json");
    assert.deepEqual(JSON.parse(readFileSync(saved, "utf8")).symbols, ["MSFT"]);
  } finally {
    lifetime.resolve();
  }
} finally {
  rmSync(dir, { recursive: true, force: true });
}
