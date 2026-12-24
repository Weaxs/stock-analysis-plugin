// Run with node tests/test_dsh_client.mjs. Check registration and message routing, not rendering.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { runInNewContext } from "node:vm";
import { transformSync } from "esbuild";

const source = readFileSync(new URL("../dsh/client.ts", import.meta.url), "utf8");
const { code } = transformSync(source, { loader: "ts", format: "iife" });
const origin = "https://example.test";
const slot = "sidebar.right.pane.tab";

for (const sidebar of [false, true]) {
  const entries = new Map();
  const cleanups = [];
  const opened = [], drafts = [];
  let definition, onMessage, plugin;
  const window = {
    __ModuleLoader__: { load: module => { plugin = module; } },
    addEventListener: (_, handler) => { onMessage = handler; },
    removeEventListener: (_, handler) => { assert.equal(handler, onMessage); onMessage = undefined; },
  };
  runInNewContext(code, { window, location: { origin }, URLSearchParams,
    document: { documentElement: { dataset: { platform: "darwin" } } },
    getComputedStyle: () => ({ getPropertyValue: () => "" }),
  });
  const services = {
    uiWorkspace: { startSession: (_, options) => drafts.push(options) },
    sessions: { list: { getSnapshot: () => ({ phase: "ready" }) } },
    workspaces: { list: { getSnapshot: () => ({ phase: "ready", items: [{}] }) } },
    layout: { selectPanel: key => opened.push(key) },
    theme: { getTheme: () => ({ active: { colorScheme: "dark" } }) },
    locale: { register: () => () => {}, bind: () => () => "自选股" },
    sidebarRightTabs: sidebar && { register(spec) { definition = spec; return () => { definition = undefined; }; } },
    slots: {
      inject: (_, register) => register(),
      register(spec, body) { entries.set(spec.name, { spec, body }); return () => entries.delete(spec.name); },
    },
    get: name => services[name], on() {},
    inject(deps, apply) { if (deps.every(key => services[key])) apply(services); },
    effect(fn) { cleanups.push(fn()); },
  };
  const effects = [];
  plugin.factory(() => ({
    createElement: (type, props) => ({ type, props }), useRef: current => ({ current }),
    useState: init => [init()], useEffect: fn => effects.push(fn),
  })).apply(services);
  const main = entries.get("main").spec.key;
  assert.equal(entries.get("sidebar.panellist").spec.id, main);
  assert.equal(entries.has(slot), sidebar);
  if (sidebar) {
    assert.equal(definition.id, entries.get(slot).spec.key);
    assert.equal(definition.guide[0].title(), definition.title());
    const panel = entries.get(slot).body({});
    const frame = panel.type(panel.props);
    assert.equal(frame.type, "iframe");
    assert.equal(frame.props.src, "/stock-analysis/?sidebar=1&theme=dark");
    const source = { postMessage() {} };
    frame.props.ref.current = { contentWindow: source };
    const unmount = effects.map(fn => fn()).filter(Boolean);
    const open = { source, origin, data: { type: "stock-analysis:open-dashboard" } };
    onMessage({ ...open, source: {} });
    onMessage({ ...open, origin: "https://other.test" });
    assert.equal(opened.length, 0);
    onMessage(open);
    assert.deepEqual(opened, [main]);
    onMessage({ source, origin, data: { type: "stock-analysis:ask-agent", prompt: "分析" } });
    assert.deepEqual(drafts.map(d => [d.prompt, d.whenDraftExists]), [["分析", "append"]]);
    unmount.forEach(fn => fn());
    onMessage(open);
    assert.equal(opened.length, 1);
  }
  cleanups.reverse().forEach(fn => fn());
  assert.equal(definition, undefined);
  assert.equal(entries.has(slot), false);
  assert.equal(onMessage, undefined);
}
console.log("dsh client registration and sidebar bridge OK");
