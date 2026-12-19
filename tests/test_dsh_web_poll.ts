import assert from "node:assert/strict";
import vm from "node:vm";
import { build } from "esbuild";

function element() {
  const listeners = new Map<string, Array<(event: unknown) => void>>();
  const styleProps = new Map<string, string>();
  return {
    listeners,
    hidden: false,
    disabled: false,
    textContent: "",
    innerHTML: "",
    className: "",
    value: "",
    dataset: {} as Record<string, string>,
    children: [] as unknown[],
    style: {
      props: styleProps,
      setProperty(name: string, value: string) { styleProps.set(name, value); },
      removeProperty(name: string) { styleProps.delete(name); },
    },
    classList: { add() {}, remove() {}, toggle() {} },
    clientWidth: 100,
    scrollWidth: 100,
    offsetWidth: 0,
    offsetHeight: 0,
    addEventListener(type: string, fn: (event: unknown) => void) {
      listeners.set(type, [...(listeners.get(type) ?? []), fn]);
    },
    append(...nodes: unknown[]) { this.children.push(...nodes); },
    appendChild(node: unknown) { this.children.push(node); },
    replaceChildren(...nodes: unknown[]) { this.children.length = 0; this.children.push(...nodes); },
    remove() {},
    setAttribute() {}, focus() {}, scrollBy() {}, scrollIntoView() {},
    querySelector() { return element(); },
    querySelectorAll() { return []; },
    closest() { return null; },
    getBoundingClientRect() { return { top: 0, left: 0, width: 100, height: 100 }; },
  };
}

const elements = new Map<string, ReturnType<typeof element>>();
const byId = (id: string) => {
  if (!elements.has(id)) elements.set(id, element());
  return elements.get(id)!;
};
const storage = new Map<string, string>();
const document = {
  visibilityState: "visible",
  documentElement: element(),
  getElementById: byId,
  createElement: element,
  createElementNS: element,
  createTextNode: (text: string) => ({ textContent: text }),
  querySelector: () => element(),
  querySelectorAll: () => [],
  addEventListener() {},
};
const windowListeners = new Map<string, Array<(event: unknown) => void>>();
const postedMessages: unknown[] = [];
const window = {
  innerWidth: 1024,
  parent: null as unknown,
  prompt: undefined as ((msg?: string, def?: string) => string | null) | undefined,
  postMessage(msg: unknown) { postedMessages.push(msg); },
  addEventListener(type: string, fn: (event: unknown) => void) {
    windowListeners.set(type, [...(windowListeners.get(type) ?? []), fn]);
  },
};
window.parent = window;

let resolveFirst!: (value: unknown) => void;
const firstSnapshot = new Promise(resolve => { resolveFirst = resolve; });
let resolveFollowUp!: (value: unknown) => void;
const followUpSnapshot = new Promise(resolve => { resolveFollowUp = resolve; });
const snapshotCalls: string[] = [];
const writeCalls: unknown[] = [];
const searchCalls: string[] = [];
const pendingSearch: { resolve?: (value: unknown) => void } = {};
let holdNextSearch = false;
const copiedTexts: string[] = [];
let clipboardShouldReject = false;
const navigatorMock = {
  clipboard: {
    writeText: async (text: string) => {
      if (clipboardShouldReject) throw new Error("clipboard denied");
      copiedTexts.push(text);
    },
  },
};
const fundAndAdvisor = [
  {
    symbol: "018147", region: "fund",
    quote: { name: "建信新兴市场混合(QDII)C", nav: 1.716, nav_date: "2026-11-18", change_pct: 1.06 },
    trend: [{ date: "2026-11-18", close: 1.716 }],
  },
  {
    symbol: "TIAA001001", region: "advisor",
    quote: { name: "长钱账户", advisor_org: "嘉实财富管理有限公司" },
    trend: null,
  },
];
let currentPhases: Record<string, { phase?: string }> = {};
function payload(tradeDate: string | null = null) {
  return {
    watchlist: fundAndAdvisor, ribbon: [], phases: currentPhases,
    market: { region: "cn", indices: [] },
    stats: {
      cn: {
        value: { trade_date: tradeDate, up_count: 190, down_count: 10 },
        error: null, updatedAt: "2026-12-11T07:30:00Z", loading: false,
      },
    },
    sectors: { value: { top: [], bottom: [] }, error: null, updatedAt: null, loading: false },
    pending: 0, fetchedAt: new Date().toISOString(),
  };
}
let snapshotFailed = false;
let refreshFailed = false;
async function fetch(path: string, options: { method?: string; body?: string } = {}) {
  if (path.startsWith("./api/snapshot")) {
    snapshotCalls.push(path);
    if (snapshotFailed) throw new Error("offline");
    const value = snapshotCalls.length === 1 ? await firstSnapshot
      : snapshotCalls.length === 2 ? await followUpSnapshot : payload();
    return { ok: true, status: 200, json: async () => value };
  }
  if (path === "./api/refresh" && refreshFailed) throw new Error("offline");
  if (path === "./api/refresh") return { ok: true, status: 200, json: async () => ({}) };
  if (path === "./api/watchlist") {
    writeCalls.push(JSON.parse(options.body ?? "{}"));
    return { ok: true, status: 200, json: async () => ({ symbols: ["AAPL"] }) };
  }
  if (path.startsWith("./api/search")) {
    searchCalls.push(path);
    const body = { query: path, results: [{ symbol: "600519", name: "贵州茅台", region: "cn", score: 1 }] };
    if (holdNextSearch) {
      holdNextSearch = false;
      const deferred = new Promise(resolve => { pendingSearch.resolve = resolve; });
      const value = await deferred;
      return { ok: true, status: 200, json: async () => value };
    }
    return {
      ok: true,
      status: 200,
      json: async () => body,
    };
  }
  throw new Error("unexpected fetch: " + path);
}

const timers = new Map<number, unknown>();
let nextTimer = 1;
const sandbox = {
  document,
  window,
  navigator: navigatorMock,
  location: { search: "", origin: "http://dashboard.local" },
  localStorage: {
    getItem: (key: string) => storage.get(key) ?? null,
    setItem: (key: string, value: string) => storage.set(key, value),
  },
  fetch,
  AbortController,
  URLSearchParams,
  Intl,
  console,
  setTimeout: (fn: unknown) => { const id = nextTimer++; timers.set(id, fn); return id; },
  clearTimeout: (id: number) => { timers.delete(id); },
};
const result = await build({
  entryPoints: ["dsh/web/app.ts"],
  bundle: true,
  write: false,
  format: "iife",
  platform: "browser",
  target: "es2020",
});
storage.set("stock-dashboard:v2:prefs", JSON.stringify({ alerts: { "018147": { above: 1.6 } } }));
storage.set("stock-dashboard:v3:snapshot", JSON.stringify({ savedAt: Date.now(), snap: payload() }));
vm.runInNewContext(result.outputFiles[0].text, sandbox, { filename: "app.js" });

const cachedRows = JSON.stringify(byId("rows").children);
assert(cachedRows.includes("1.7160") && !cachedRows.includes("触达"), "cached data cannot trigger alerts");
assert.equal(snapshotCalls.length, 1, "page load starts the first snapshot request");
byId("symbol-input").value = "AAPL";
for (const listener of byId("add-form").listeners.get("submit") ?? []) {
  listener({ preventDefault() {} });
}
await new Promise(resolve => setTimeout(resolve, 0));
assert.deepEqual(writeCalls, [{ op: "add", symbols: ["AAPL"] }]);
resolveFirst(payload("2026-12-10"));
const deadline = Date.now() + 2000;
while (snapshotCalls.length < 2 && Date.now() < deadline) {
  await new Promise(resolve => setTimeout(resolve, 5));
}
assert.equal(snapshotCalls.length, 2, "an addition during an unresolved poll triggers a follow-up snapshot");
const datedBreadth = JSON.stringify(byId("market-body").children);
assert(datedBreadth.includes("交易日 2026-12-10"), "A-share breadth shows the source trading date, not the fetch date");
assert.match(datedBreadth, /更新于 \d{2}:\d{2}/, "breadth fetch time is labeled separately");
assert(!datedBreadth.includes("统计于"));
assert(datedBreadth.includes("上涨 190"), "prior-session counts remain visible");
resolveFollowUp(payload());
await new Promise(resolve => setTimeout(resolve, 0));
const undatedBreadth = JSON.stringify(byId("market-body").children);
assert(undatedBreadth.includes("日期未知"), "A-share breadth with no source date is labeled unknown");
assert(undatedBreadth.includes("上涨 190"), "undated counts remain visible");
assert(!undatedBreadth.includes("2026-12-10"), "a previous snapshot's date is not reused");
const rows = JSON.stringify(byId("rows").children);
for (const label of ["场外基金", "1.7160", "净值日 2026-11-18", "投顾组合", "无统一净值", "嘉实财富管理有限公司"]) {
  assert(rows.includes(label), `watchlist is missing ${label}`);
}
const filters = JSON.stringify(byId("filters").children);
assert(filters.includes("场外基金 1") && filters.includes("投顾组合 1"));
assert(!rows.includes("美股"));
assert(rows.includes("触达 ≥ 1.6"), "first live snapshot restores alerts");

// Undo bar appears after removing an item and re-adds it when clicked.
const removeBtn = { dataset: { remove: "018147", label: "建信新兴市场混合(QDII)C" } };
for (const listener of byId("rows").listeners.get("click") ?? []) {
  listener({ target: { closest: (sel: string) => (sel === "button[data-remove]" ? removeBtn : null) } });
}
await new Promise(resolve => setTimeout(resolve, 10));
assert.deepEqual(writeCalls.at(-1), { op: "remove", symbols: ["018147"] });
assert.equal(byId("watch-undo").hidden, false, "undo bar becomes visible after remove");
const undoBtn = { dataset: { undo: "018147" } };
for (const listener of byId("watch-undo").listeners.get("click") ?? []) {
  listener({ target: { closest: (sel: string) => (sel === "button[data-undo]" ? undoBtn : null) } });
}
await new Promise(resolve => setTimeout(resolve, 10));
assert.deepEqual(writeCalls.at(-1), { op: "add", symbols: ["018147"] });
assert.equal(byId("watch-undo").hidden, true, "undo bar hides once clicked");

// Theme message clears stale inline palette variables when a token is omitted.
for (const listener of windowListeners.get("message") ?? []) {
  listener({ origin: "http://dashboard.local", source: window, data: { type: "stock-analysis:theme", scheme: "dark", palette: { bg: "#111111" } } });
}
assert.equal(document.documentElement.style.props.get("--bg"), "#111111");
for (const listener of windowListeners.get("message") ?? []) {
  listener({ origin: "http://dashboard.local", source: window, data: { type: "stock-analysis:theme", scheme: "light", palette: {} } });
}
assert.equal(document.documentElement.style.props.has("--bg"), false, "omitted theme token is removed");

// Quick analyze copies prompt to clipboard into #watch-toast WITHOUT clobbering an active #watch-undo bar.
for (const listener of byId("rows").listeners.get("click") ?? []) {
  listener({ target: { closest: (sel: string) => (sel === "button[data-remove]" ? removeBtn : null) } });
}
await new Promise(resolve => setTimeout(resolve, 10));
assert.equal(byId("watch-undo").hidden, false, "undo bar visible before toast");

const analyzeBtn = { dataset: { analyze: "018147", label: "建信新兴市场混合(QDII)C" } };
for (const listener of byId("rows").listeners.get("click") ?? []) {
  listener({ target: { closest: (sel: string) => (sel === "button[data-analyze]" ? analyzeBtn : null) } });
}
await new Promise(resolve => setTimeout(resolve, 10));
assert.equal(postedMessages.some(m => (m as { type?: string }).type === "stock-analysis:ask-agent"), false);
assert.equal(copiedTexts.length, 1);
assert(copiedTexts[0].includes("018147"));
assert.equal(byId("watch-toast").hidden, false, "toast renders in dedicated #watch-toast");
assert(JSON.stringify(byId("watch-toast").children).includes("已复制"));
assert.equal(byId("watch-undo").hidden, false, "toast must not hide active undo bar");
assert(JSON.stringify(byId("watch-undo").children).includes("撤销"), "undo button preserved while toast is shown");

clipboardShouldReject = true;
for (const listener of byId("rows").listeners.get("click") ?? []) {
  listener({ target: { closest: (sel: string) => (sel === "button[data-analyze]" ? analyzeBtn : null) } });
}
await new Promise(resolve => setTimeout(resolve, 10));
assert(JSON.stringify(byId("watch-toast").children).includes("剪贴板不可用"));
clipboardShouldReject = false;

// Group & price alert thresholds: whitespace like '>= 1.5' parses cleanly, invalid non-empty input preserves existing alert.
window.prompt = () => "核心";
const groupBtn = { dataset: { group: "018147", label: "建信新兴市场混合(QDII)C" } };
for (const listener of byId("rows").listeners.get("click") ?? []) {
  listener({ target: { closest: (sel: string) => (sel === "button[data-group]" ? groupBtn : null) } });
}
window.prompt = () => ">= 1.5";
const alertBtn = { dataset: { alert: "018147", label: "建信新兴市场混合(QDII)C" } };
for (const listener of byId("rows").listeners.get("click") ?? []) {
  listener({ target: { closest: (sel: string) => (sel === "button[data-alert]" ? alertBtn : null) } });
}
const updatedRows = JSON.stringify(byId("rows").children);
assert(updatedRows.includes("#核心"), "custom group badge rendered");
assert(updatedRows.includes("触达 ≥ 1.5"), "triggered price alert badge rendered with whitespace in input");

window.prompt = () => "not-a-valid-alert";
for (const listener of byId("rows").listeners.get("click") ?? []) {
  listener({ target: { closest: (sel: string) => (sel === "button[data-alert]" ? alertBtn : null) } });
}
assert(JSON.stringify(byId("watch-toast").children).includes("提醒格式无效"), "invalid alert format notifies user in toast");
assert(JSON.stringify(byId("watch-undo").children).includes("撤销"), "invalid alert toast preserves undo bar");
assert(JSON.stringify(byId("rows").children).includes("触达 ≥ 1.5"), "existing alert preserved after invalid input");

// A retained price is still visible, but only a fresh quote can trigger an alert.
async function checkAlert(expected: boolean) {
  for (const listener of byId("refresh").listeners.get("click") ?? []) await listener({});
  await new Promise(resolve => setTimeout(resolve, 0));
  const rows = JSON.stringify(byId("rows").children);
  assert(rows.includes("1.7160"));
  assert.equal(rows.includes("触达 ≥ 1.5"), expected);
}
const fund = fundAndAdvisor[0];
Object.assign(fund, { quoteError: "provider offline" });
await checkAlert(false);
Object.assign(fund, { quoteError: null });
Object.assign(fund.quote!, { stale: true });
await checkAlert(false);
Object.assign(fund.quote!, { stale: false });
await checkAlert(true);
refreshFailed = true;
await checkAlert(false);
refreshFailed = false;
await checkAlert(true);
snapshotFailed = true;
await checkAlert(false);
snapshotFailed = false;
await checkAlert(true);

// Full pinyin search reaches /api/search, switching to another valid query clears stale suggestions immediately.
byId("symbol-input").value = "guizhoumaotai";
for (const listener of byId("symbol-input").listeners.get("input") ?? []) {
  listener({});
}
const pinyinTimer = [...timers.values()].at(-1) as (() => void) | undefined;
if (typeof pinyinTimer === "function") pinyinTimer();
await new Promise(resolve => setTimeout(resolve, 10));
assert(searchCalls.some(p => p.includes("guizhoumaotai")), "full pinyin reaches /api/search");
assert(JSON.stringify(byId("search-results").children).includes("贵州茅台"));

// Switching query to "腾讯" clears the previous "贵州茅台" suggestions during the 250ms debounce window.
byId("symbol-input").value = "腾讯";
for (const listener of byId("symbol-input").listeners.get("input") ?? []) {
  listener({});
}
assert.equal(byId("search-results").hidden, true, "switching valid query immediately hides stale suggestions");
assert.equal(byId("search-results").children.length, 0, "switching valid query clears stale suggestion buttons");

const beforeCodeCount = searchCalls.length;
byId("symbol-input").value = "600519";
for (const listener of byId("symbol-input").listeners.get("input") ?? []) {
  listener({});
}
assert.equal(byId("search-results").hidden, true, "exact code hides search results immediately");
assert.equal(searchCalls.length, beforeCodeCount, "exact code does not trigger /api/search");

const beforeDelayedCount = searchCalls.length;
holdNextSearch = true;
byId("symbol-input").value = "茅台";
for (const listener of byId("symbol-input").listeners.get("input") ?? []) {
  listener({});
}
const delayedTimer = [...timers.values()].at(-1) as (() => void) | undefined;
if (typeof delayedTimer === "function") delayedTimer();
await new Promise(resolve => setTimeout(resolve, 5));
assert.equal(searchCalls.length, beforeDelayedCount + 1, "delayed search request must start before clearing input");
assert.equal(typeof pendingSearch.resolve, "function", "delayed search promise resolver must be registered");
// Clear input before the in-flight search finishes.
byId("symbol-input").value = "";
for (const listener of byId("symbol-input").listeners.get("input") ?? []) {
  listener({});
}
assert.equal(byId("search-results").hidden, true);
pendingSearch.resolve!({ query: "茅台", results: [{ symbol: "600519", name: "贵州茅台", region: "cn", score: 1 }] });
await new Promise(resolve => setTimeout(resolve, 10));
assert.equal(byId("search-results").hidden, true, "stale search response must not reopen cleared dropdown");

// UX polish: currency prefix, focus bar, keyboard-accessible row expansion, neutral prompts, and session-aware rhythm.
const liveRowsText = JSON.stringify(byId("rows").children);
assert(liveRowsText.includes("¥"), "currency symbol renders with fund/CN price");
assert(liveRowsText.includes('"expand":"018147"'), "each row renders a keyboard-accessible expand button");
assert.equal(byId("watch-focus").hidden, false, "focus bar surfaces alert-hit items");
assert(JSON.stringify(byId("watch-focus").children).includes("触达 ≥ 1.5"), "focus pill explains why item is highlighted");

// Stale quotes are excluded from focus bar (including percentage-change / amplitude branches).
Object.assign(fundAndAdvisor[0].quote!, { stale: true, change_pct: 6.5 });
for (const listener of byId("refresh").listeners.get("click") ?? []) await listener({});
await new Promise(resolve => setTimeout(resolve, 10));
assert.equal(byId("watch-focus").hidden, true, "stale quote does not appear in focus bar");
Object.assign(fundAndAdvisor[0].quote!, { stale: false, change_pct: 1.06 });
for (const listener of byId("refresh").listeners.get("click") ?? []) await listener({});
await new Promise(resolve => setTimeout(resolve, 10));
assert.equal(byId("watch-focus").hidden, false, "fresh quote restores focus bar");

// Activating the native expand button toggles inline detail row with scenario actions.
const expandBtn = { dataset: { expand: "018147" } };
for (const listener of byId("rows").listeners.get("click") ?? []) {
  listener({ target: { closest: (sel: string) => (sel === "button[data-expand]" ? expandBtn : null) } });
}
const expandedRows = JSON.stringify(byId("rows").children);
assert(expandedRows.includes("全面体检") && expandedRows.includes("异动归因") && expandedRows.includes("关键位评估"), "expanding row renders scenario action buttons");

// Copied prompt carries configured alert levels without fabricating holding status.
copiedTexts.length = 0;
const actionAnalyze = { dataset: { analyze: "018147", label: "建信新兴市场混合(QDII)C", mode: "action" } };
for (const listener of byId("rows").listeners.get("click") ?? []) {
  listener({ target: { closest: (sel: string) => (sel === "button[data-analyze]" ? actionAnalyze : null) } });
}
await new Promise(resolve => setTimeout(resolve, 10));
assert(copiedTexts.at(-1)?.includes("关注价位：上方 1.5"), "copied prompt carries configured alert level");
assert(!copiedTexts.at(-1)?.includes("我目前空仓观察"), "copied prompt does not fabricate holding status");

// Unknown market phases keep rhythm action hidden; explicit phases drive button label and prompt.
assert.equal(byId("rhythm-action").hidden, true, "rhythm action stays hidden until a market phase is known");

// Mixed closed + unknown watched regions must not fall back to global closed rhythm.
const apple = {
  symbol: "AAPL", region: "us",
  quote: { name: "Apple", price: 200, change_pct: 0.5 },
  trend: null,
} as unknown as (typeof fundAndAdvisor)[number];
fundAndAdvisor.push(apple);
currentPhases = { cn: { phase: "closed" } };
for (const listener of byId("refresh").listeners.get("click") ?? []) await listener({});
await new Promise(resolve => setTimeout(resolve, 10));
assert.equal(byId("rhythm-action").hidden, true, "closed CN + unknown US keeps rhythm action hidden");
fundAndAdvisor.pop();

currentPhases = { cn: { phase: "closed" } };
for (const listener of byId("refresh").listeners.get("click") ?? []) await listener({});
await new Promise(resolve => setTimeout(resolve, 10));
assert.equal(byId("rhythm-action").hidden, false, "explicit closed phase shows rhythm action");
assert.equal(byId("rhythm-action").textContent, "休市深研");
copiedTexts.length = 0;
for (const listener of byId("rhythm-action").listeners.get("click") ?? []) {
  listener({});
}
await new Promise(resolve => setTimeout(resolve, 10));
assert(copiedTexts.length === 1 && copiedTexts[0].includes("018147"), "rhythm action copies session-aware watchlist prompt");

currentPhases = { cn: { phase: "post_market" }, us: { phase: "pre_market" } };
for (const listener of byId("refresh").listeners.get("click") ?? []) await listener({});
await new Promise(resolve => setTimeout(resolve, 10));
assert.equal(byId("rhythm-action").textContent, "今日复盘", "CN post_market shows 今日复盘 even when US is pre_market");

currentPhases = { cn: { phase: "lunch_break" }, us: { phase: "closed" } };
for (const listener of byId("refresh").listeners.get("click") ?? []) await listener({});
await new Promise(resolve => setTimeout(resolve, 10));
assert.equal(byId("rhythm-action").textContent, "盘中异动速览", "CN lunch_break stays in intraday rhythm");

// Detail row uses colSpan=7 when turnover column is hidden (fund/advisor rows have no turnover).
const detailRow = byId("rows").children.find((node: unknown) => (node as { className?: string }).className === "detail-row") as { children?: Array<{ colSpan?: number }> } | undefined;
assert.equal(detailRow?.children?.[0]?.colSpan, 7, "detail row colSpan matches 7 visible columns when turnover is hidden");

// Multi-select compare bar appears when >= 2 rows are selected and copies a compare_stocks prompt.
assert.equal(byId("watch-compare").hidden, true, "compare bar hidden before selection");
for (const sym of ["018147", "TIAA001001"]) {
  const selBtn = { dataset: { select: sym } };
  for (const listener of byId("rows").listeners.get("click") ?? []) {
    listener({ target: { closest: (sel: string) => (sel === "button[data-select]" ? selBtn : null) } });
  }
}
assert.equal(byId("watch-compare").hidden, false, "compare bar visible when 2 items selected");
copiedTexts.length = 0;
const copyCompareBtn = { dataset: { compareCopy: "1" } };
async function copyComparison() {
  for (const listener of byId("watch-compare").listeners.get("click") ?? []) {
    listener({ target: { closest: (sel: string) => (sel === "button[data-compare-copy]" ? copyCompareBtn : null) } });
  }
  await new Promise(resolve => setTimeout(resolve, 10));
}
await copyComparison();
assert(
  copiedTexts.at(-1)?.includes("compare_stocks")
  && copiedTexts.at(-1)?.includes("单位净值 ¥1.7160，净值日 2026-11-18")
  && copiedTexts.at(-1)?.includes("TIAA001001"),
  "compare bar labels fund NAV with date instead of current trading price",
);

// Stale quotes omit retained prices in compare_stocks prompt.
Object.assign(fundAndAdvisor[0].quote!, { stale: true });
copiedTexts.length = 0;
await copyComparison();
assert.equal(copiedTexts.length, 1, "stale quote still copies compare_stocks prompt");
assert(
  copiedTexts[0].includes("compare_stocks") && copiedTexts[0].includes("018147") && copiedTexts[0].includes("TIAA001001"),
  "stale compare prompt includes tool name and both selected symbols",
);
assert(!copiedTexts[0].includes("1.7160"), "stale quote omits retained price in compare prompt");
Object.assign(fundAndAdvisor[0].quote!, { stale: false });

// Whole-snapshot refresh failure also omits retained prices and change in compare prompt.
const origTrend = fundAndAdvisor[0].trend;
fundAndAdvisor[0].trend = [{ date: "2026-11-17", close: 1.6 }, { date: "2026-11-18", close: 1.716 }];
for (const listener of byId("refresh").listeners.get("click") ?? []) await listener({});
await new Promise(resolve => setTimeout(resolve, 10));
copiedTexts.length = 0;
await copyComparison();
assert(copiedTexts[0]?.includes("1.7160") && copiedTexts[0]?.includes("2026-11-17 至 2026-11-18 +7.25%"), "short history uses actual dates");

snapshotFailed = true;
for (const listener of byId("refresh").listeners.get("click") ?? []) await listener({});
await new Promise(resolve => setTimeout(resolve, 10));
copiedTexts.length = 0;
await copyComparison();
assert.equal(copiedTexts.length, 1, "failed refresh still copies compare_stocks prompt");
assert(
  copiedTexts[0].includes("compare_stocks") && copiedTexts[0].includes("018147") && copiedTexts[0].includes("TIAA001001"),
  "failed refresh compare prompt preserves both selected symbols",
);
assert(!copiedTexts[0].includes("1.7160") && !copiedTexts[0].includes("7.25%"), "failed refresh omits retained price and change");
snapshotFailed = false;
Object.assign(apple, { trend: fundAndAdvisor[0].trend, trendError: "refresh failed" });
fundAndAdvisor[0].trend = origTrend;
fundAndAdvisor.push(apple);
for (const listener of byId("refresh").listeners.get("click") ?? []) await listener({});
await new Promise(resolve => setTimeout(resolve, 10));
for (const listener of byId("rows").listeners.get("click") ?? []) {
  listener({ target: { closest: (sel: string) => sel === "button[data-select]" ? { dataset: { select: "AAPL" } } : null } });
}
await copyComparison();
assert(copiedTexts.at(-1)?.includes("200.00") && !copiedTexts.at(-1)?.includes("7.25%"), "failed trend omits old change but keeps fresh price");
fundAndAdvisor.pop();

const clearCompareBtn = { dataset: { compareClear: "1" } };
for (const listener of byId("watch-compare").listeners.get("click") ?? []) {
  listener({ target: { closest: (sel: string) => (sel === "button[data-compare-clear]" ? clearCompareBtn : null) } });
}
assert.equal(byId("watch-compare").hidden, true, "clearing selection hides compare bar");

// Empty-state preset button adds preset symbols via /api/watchlist.
const presetBtn = { dataset: { preset: "cn-core" } };
for (const listener of byId("rows").listeners.get("click") ?? []) {
  listener({ target: { closest: (sel: string) => (sel === "button[data-preset]" ? presetBtn : null) } });
}
await new Promise(resolve => setTimeout(resolve, 10));
assert.deepEqual(writeCalls.at(-1), { op: "add", symbols: ["600519", "300750", "510300"] }, "empty-state preset imports symbols");

console.log("dsh web: watchlist polling, fund NAV, advisor rows, search, groups, alerts, analyze, undo, UX polish, compare and presets passed");
