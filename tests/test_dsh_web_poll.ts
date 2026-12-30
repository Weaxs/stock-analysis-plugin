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
    showModal() { this.hidden = false; }, close() { this.hidden = true; },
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
type TestElement = ReturnType<typeof element>;
function reportBadges(node: TestElement): TestElement[] {
  if (node.dataset?.report) return [node];
  return (node.children ?? []).flatMap(child => reportBadges(child as TestElement));
}
const document = {
  body: element(),
  visibilityState: "visible",
  documentElement: element(),
  getElementById: byId,
  createElement: element,
  createElementNS: element,
  createTextNode: (text: string) => ({ textContent: text }),
  querySelector: (selector: string) => selector === ".quotes thead" ? byId("thead") : element(),
  querySelectorAll: (selector: string) => selector === "[data-report]" ? reportBadges(byId("rows")) : [],
  addEventListener() {},
};
const windowListeners = new Map<string, Array<(event: unknown) => void>>();
const postedMessages: unknown[] = [];
const window = {
  innerWidth: 1024,
  parent: null as unknown,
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
let digest: unknown;
function payload(tradeDate: string | null = null) {
  return {
    digest, watchlist: fundAndAdvisor, phases: currentPhases,
    ribbon: ["cn", "hk", "us", "jp", "kr", "tw"].map(region => ({
      region, code: region, quote: { price: 12345.67, change_pct: 1.23 },
      trend: [{ close: 12000 }, { close: 12345.67 }],
    })),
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
let peerCompanies: { symbol: string; metrics: { name: string; basis: string }[] }[] = [];
const peerReads: string[] = [];
const heldReports = new Map<string, () => void>();
const abortedReports: string[] = [];
async function fetch(path: string, options: { method?: string; body?: string; signal?: AbortSignal } = {}) {
  if (path.startsWith("./api/research?")) {
    const query = new URL(path, "http://dashboard.local").searchParams;
    const symbol = query.get("symbol")!;
    if (query.get("view") === "peers") {
      peerCompanies = JSON.parse(options.body!).companies;
      return { ok: true, status: 200, json: async () => ({ metrics: {} }) };
    }
    peerReads.push(symbol);
    if (["AAPL", "MSFT", "AMD", "GOOG"].includes(symbol)) {
      const signal = options.signal!;
      await new Promise<void>((resolve, reject) => {
        const abort = () => {
          abortedReports.push(symbol);
          reject(signal.reason);
        };
        signal.throwIfAborted();
        signal.addEventListener("abort", abort, { once: true });
        heldReports.set(symbol, () => {
          signal.removeEventListener("abort", abort);
          resolve();
        });
      }).finally(() => heldReports.delete(symbol));
    }
    if (symbol === "NVDA") return { ok: false, status: 502, json: async () => ({ error: "missing report" }) };
    return { ok: true, status: 200, json: async () => ({
      symbol, sector: "Technology",
      snapshot: { regularMarketTime: ["AMD", "GOOG"].includes(symbol) ? 1767214800 : null },
      periods: [{ period_end: "2025-12-31", revenue_basis: "Total Revenue", fcf_yield: 4,
        gross_margin: 20, gross_margin_basis: symbol === "AAPL" ? "source1" : "source2" }],
    }) };
  }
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
  if (path.startsWith("./api/calendar")) return { ok: true, status: 200, json: async () => ({
    events: fundAndAdvisor.some(item => item.symbol === "000001")
      ? [{ category: "earnings", symbol: "000001", date: "2026-03-09", in_watchlist: true, title: "年报", status: "预约" }]
      : [],
  }) };
  if (path.endsWith("&view=sector")) return { ok:true, status:200, json: async () => ({ name:"科技",kind:"行业",source:"test" }) };
  if (path === "./api/comparison?symbol=018147&symbol=AAPL") {
    return { ok: true, status: 200, json: async () => ({
      dates: ["2026-11-13", "2026-11-16", "2026-11-17", "2026-11-18"],
      series: { "018147": [100, 102, 101, 105], AAPL: [100, 102, 101, 105] },
      correlations: [{ symbols: ["018147", "AAPL"], correlation: 1, samples: 3 }],
    }) };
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

const timers = new Map<number, { fn: () => void; delay: number }>();
let nextTimer = 1;
let fakeNow: number | undefined;
let expiryTimer: (() => void) | undefined;
const sandbox = {
  Date: class extends Date { static now() { return fakeNow ?? Date.now(); } },
  document,
  window,
  navigator: navigatorMock,
  location: { search: "", origin: "http://dashboard.local" },
  localStorage: {
    getItem: (key: string) => storage.get(key) ?? null,
    setItem: (key: string, value: string) => storage.set(key, value),
  },
  fetch,
  AbortController, AbortSignal,
  URLSearchParams,
  Intl,
  console,
  setTimeout: (fn: () => void, delay: number) => {
    if (delay === 60000) expiryTimer = fn;
    const id = nextTimer++;
    timers.set(id, { fn, delay });
    return id;
  },
  clearTimeout: (id: number) => { timers.delete(id); },
};
const result = await build({
  entryPoints: ["dashboard/web/app.ts"],
  bundle: true,
  write: false,
  format: "iife",
  platform: "browser",
  target: "es2020",
});
storage.set("stock-dashboard:v2:prefs", JSON.stringify({ alerts: { "018147": { above: 1.6 } } }));
storage.set("stock-dashboard:v3:snapshot", JSON.stringify({ savedAt: Date.now(), snap: payload() }));
vm.runInNewContext(result.outputFiles[0].text, sandbox, { filename: "app.js" });

const ribbon = JSON.stringify(byId("ribbon").children);
assert.equal(byId("ribbon").children.length, 6);
const [cnGroup, hkGroup] = byId("ribbon").children;
assert(JSON.stringify(cnGroup).includes("上涨 190 家"));
assert(JSON.stringify(cnGroup).includes("breadth-bar"));
assert(!JSON.stringify(hkGroup).includes("上涨 190 家"));
assert(ribbon.includes("12,345.67") && ribbon.includes("+1.23%"));
assert(!ribbon.includes("spark"), "market overview stays numeric even when trends are available");

assert(byId("watch-stats").hidden, "cached data cannot drive live breadth");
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

function clickRow(selector: string, dataset: Record<string, string>) {
  for (const listener of byId("rows").listeners.get("click") ?? []) {
    listener({ target: { closest: (sel: string) => sel === selector ? { dataset } : null } });
  }
}
function saveSettings() {
  for (const listener of byId("preferences-form").listeners.get("submit") ?? []) listener({ preventDefault() {} });
}
clickRow("button[data-settings]", { settings: "018147" });
byId("group-name").value = "核心";
byId("price-above").value = "1.5";
saveSettings();
const updatedRows = JSON.stringify(byId("rows").children);
assert(updatedRows.includes("#核心") && updatedRows.includes("触达 ≥ 1.5"));
clickRow("button[data-settings]", { settings: "018147" });
assert.equal(byId("price-above").value, "1.5");
byId("price-below").value = "2";
saveSettings();
assert.match(byId("preferences-error").textContent, /应高于/);
assert(JSON.stringify(byId("watch-undo").children).includes("撤销"));
assert(JSON.stringify(byId("rows").children).includes("触达 ≥ 1.5"));
for (const listener of byId("preferences-cancel").listeners.get("click") ?? []) listener({});

// A retained price is still visible, but only a fresh quote can trigger an alert.
async function checkAlert(expected: boolean) {
  for (const listener of byId("refresh").listeners.get("click") ?? []) await listener({});
  await new Promise(resolve => setTimeout(resolve, 0));
  const rows = JSON.stringify(byId("rows").children);
  assert(rows.includes("1.7160"));
  assert.equal(rows.includes("触达 ≥ 1.5"), expected);
  assert.equal(JSON.stringify(byId("watch-focus").children).includes("触达 ≥ 1.5"), expected);
}
const fund = fundAndAdvisor[0];
Object.assign(fund, { quoteLoading: true });
await checkAlert(false);
Object.assign(fund, { quoteLoading: false });
await checkAlert(true);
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
[...timers.values()].at(-1)?.fn();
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
[...timers.values()].at(-1)?.fn();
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

async function refresh() {
  for (const listener of byId("refresh").listeners.get("click") ?? []) await listener({});
  await new Promise(resolve => setTimeout(resolve, 10));
}
const apple = {
  symbol: "AAPL", region: "us",
  quote: { name: "Apple", price: 200, change_pct: 0.5 },
  trend: null,
} as unknown as (typeof fundAndAdvisor)[number];
assert(byId("rhythm-action").hidden, "funds and advisory products have no exchange session action");
const domestic = { ...apple, quote: null, symbol: "600519", region: "cn" } as unknown as typeof apple;
for (const [symbol, region, quote] of [
  ["520500", "cn", null],
  ["sh520500", "cn", { name: "恒生创新药ETF华泰柏瑞", price: 1.2 }],
  ["sh000001", "cn", { name: "上证指数" }],
  ["QQQ", "us", { name: "Invesco QQQ", is_etf: true }],
  ["02800.HK", "hk", { name: "Tracker Fund ETF" }],
] as const) {
  fundAndAdvisor.push({ ...apple, symbol, region, quote } as unknown as typeof apple);
  await refresh();
  clickRow("button[data-expand]", { expand: symbol });
  const detail = (byId("rows").children as TestElement[]).find(row => row.dataset.detail === symbol);
  assert(detail, symbol + " still has quote details");
  assert.doesNotMatch(JSON.stringify(detail), /财务与日历/, symbol);
  fundAndAdvisor.pop();
}
fundAndAdvisor.push(domestic, apple);
currentPhases = { cn: { phase: "closed" } };
await refresh();
clickRow("button[data-expand]", { expand: "600519" });
assert.match(JSON.stringify(byId("rows").children), /财务与日历/, "allow on-demand listing checks before the first quote");
Object.assign(domestic, { quote: { ...apple.quote, change_pct: -4 } });
await refresh();
assert.match(JSON.stringify(byId("rows").children), /财务与日历/);
clickRow("button[data-expand]", expandBtn.dataset);
assert.match(JSON.stringify(byId("rhythm-action").children), /美股 · 时段未知/);
Object.assign(apple.quote, { change_pct: 4, stale: true, as_of: "2026-03-06" });
await refresh();
for (const listener of byId("heatmap").listeners.get("click") ?? []) listener({});
await new Promise(resolve => setTimeout(resolve, 0));
const heat = JSON.stringify(document.body.children.at(-1));
assert.match(heat, /美股 · 科技/);
assert.match(heat, /历史.*2026-03-06/);
assert.match(heat, /[+]4.00%/);
assert(!heat.includes("AAPL · 异动"));
assert(heat.includes("600519 · 异动"));
function movementButton(key: string) {
  const buttons = byId("watch-stats").children as Array<{ dataset: Record<string, string>; textContent: string; onclick: () => void }>;
  return buttons.find(button => button.dataset.movement === key)!;
}
assert.equal(movementButton("move").textContent, "异动 1", "exclude stale Apple quote");
movementButton("move").onclick();
assert.match(JSON.stringify(byId("rows").children), /600519/);
assert.doesNotMatch(JSON.stringify(byId("rows").children), /AAPL|018147/);
movementButton("move").onclick();
assert.match(JSON.stringify(byId("rows").children), /AAPL/);
fundAndAdvisor.push({ ...domestic, symbol: "000001" }, { ...domestic, symbol: "sh000001" });
await refresh();
function visibleReports(symbol: string) {
  const row = (byId("rows").children as TestElement[]).find(item => item.dataset.symbol === symbol);
  assert(row, symbol + " must be rendered");
  return reportBadges(row).filter(badge => !badge.hidden).map(badge => badge.textContent);
}
assert.deepEqual(visibleReports("000001"), ["03-09 财报"]);
assert.deepEqual(visibleReports("sh000001"), [], "the same-number index has no earnings date");
fundAndAdvisor.splice(-2);
const priorTrend = fund.trend;
Object.assign(fund, { trend: Array.from({ length: 6 }, (_, i) => ({ date: "2026-03-0" + (i + 1), close: 100 + i })), quoteError: "NAV unavailable" });
Object.assign(domestic, { trend: Array.from({ length: 6 }, (_, i) => ({ date: "2026-03-0" + (i + 1), close: 100 + i })) });
await refresh();
for (const listener of byId("returns-view").listeners.get("click") ?? []) listener({});
const staleFund = byId("rows").children.find(row => (row as { dataset: { symbol?: string } }).dataset.symbol === fund.symbol) as { children: ReturnType<typeof element>[] };
assert.equal((staleFund.children[3].children[0] as { textContent: string }).textContent, "—");
Object.assign(fund, { trend: priorTrend, quoteError: null });
const stageRow = byId("rows").children.find(row => (row as { dataset: { symbol?: string } }).dataset.symbol === "600519") as { children: ReturnType<typeof element>[] };
assert.equal(stageRow.children.slice(3, 6).map(cell => (cell.children[0] as { textContent: string }).textContent).join(","), "+5.00%,—,—");
for (const listener of byId("quotes-view").listeners.get("click") ?? []) listener({});
Object.assign(domestic, { trend: null });
Object.assign(apple.quote, { change_pct: 0.5, stale: false });
currentPhases = { cn: { phase: "post_market" }, us: { phase: "pre_market" } };
await refresh();
const markets = JSON.stringify(byId("rhythm-action").children);
assert(markets.includes("今日复盘") && markets.includes("盘前要点"));
for (const listener of byId("rhythm-action").listeners.get("click") ?? []) {
  listener({ target: { closest: () => ({ dataset: { market: "us" } }) } });
}
assert(copiedTexts.at(-1)?.includes("AAPL") && !copiedTexts.at(-1)?.includes("018147"));
currentPhases = { cn: { phase: "lunch_break" } };
fundAndAdvisor.pop();
await refresh();
assert.match(JSON.stringify(byId("rhythm-action").children), /盘中异动速览/);
for (const listener of byId("rhythm-action").listeners.get("click") ?? []) {
  listener({ target: { closest: () => ({ dataset: { market: "cn" } }) } });
}
assert(copiedTexts.at(-1)?.includes("600519") && !copiedTexts.at(-1)?.includes("018147") && !copiedTexts.at(-1)?.includes("TIAA"));
fundAndAdvisor.pop();
await refresh();

// Detail row uses colSpan=7 when turnover column is hidden (fund/advisor rows have no turnover).
const detailRow = byId("rows").children.find((node: unknown) => (node as { className?: string }).className === "detail-row") as { children?: Array<{ colSpan?: number }> } | undefined;
assert.equal(detailRow?.children?.[0]?.colSpan, 7, "detail row colSpan matches 7 visible columns when turnover is hidden");

// Multi-select compare bar appears when >= 2 rows are selected and copies a compare_stocks prompt.
assert.equal(byId("watch-compare").hidden, true, "compare bar hidden before selection");
assert(!JSON.stringify(byId("rows").children).includes('"select":"018147"'));
for (const listener of byId("compare-mode").listeners.get("click") ?? []) listener({});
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
fundAndAdvisor[0].trend = [{ date: "2026-11-17", close: 1.7 }, { date: "2026-11-18", close: 1.716 }];
fundAndAdvisor.push(apple);
for (const listener of byId("refresh").listeners.get("click") ?? []) await listener({});
await new Promise(resolve => setTimeout(resolve, 10));
for (const listener of byId("rows").listeners.get("click") ?? []) {
  listener({ target: { closest: (sel: string) => sel === "button[data-select]" ? { dataset: { select: "AAPL" } } : null } });
}
await copyComparison();
assert(copiedTexts.at(-1)?.includes("200.00") && !copiedTexts.at(-1)?.includes("7.25%"), "failed trend omits old change but keeps fresh price");
for (const key of ["trend", "trend", "order"]) {
  for (const listener of byId("thead").listeners.get("click") ?? []) {
    listener({ target: { closest: () => ({ dataset: { sort: key } }) } });
  }
  const sorted = JSON.stringify(byId("rows").children);
  assert(sorted.includes("018147") && sorted.indexOf("018147") < sorted.indexOf("AAPL"), "failed trend sorts after valid data");
}
clickRow("button[data-select]", { select: "TIAA001001" });
assert.match(JSON.stringify(byId("watch-compare").children), /AAPL 暂无可比走势/);
const history = [100, 102, 101, 105].map((close, i) => ({ close, date: "2026-11-" + [13, 16, 17, 18][i] }));
fundAndAdvisor[0].trend = history;
Object.assign(apple, { trend: history, trendError: null });
await refresh();
const charts = JSON.stringify(byId("watch-compare").children);
assert.match(charts, /首日 = 100/);
assert.match(charts, /105.00/);
assert.match(charts, /3 个收益区间/);
assert.match(charts, /高相关.*018147.*AAPL/);
assert.match(charts, /样本较少/);
assert.doesNotMatch(charts, /基本面对比/, "fund and stock selections are not peers");
clickRow("button[data-select]", { select: "018147" });
const extra = ["MSFT", "AMD", "GOOG", "AMZN", "NVDA", "META"];
fundAndAdvisor.push(...extra.map(symbol => ({...apple, symbol})));
await refresh();
for (const select of extra.slice(0, 5)) clickRow("button[data-select]", { select });
assert.match(JSON.stringify(byId("watch-compare").children), /基本面对比/);
const peerButton = byId("watch-compare").children.find(child =>
  (child as { textContent: string }).textContent === "基本面对比") as { onclick: () => void };
peerButton.onclick();
await new Promise(resolve => setTimeout(resolve, 0));
assert.deepEqual(peerReads, ["AAPL", "MSFT"], "leave browser connections for quote refreshes and short requests");
const researchTimers = () => [...timers.values()].filter(t => t.delay === 45_000);
assert.equal(researchTimers().length, 2, "queued requests have no running timeout");
researchTimers()[0].fn();
await new Promise(resolve => setTimeout(resolve, 0));
assert.deepEqual(abortedReports, ["AAPL"], "the 45 s timeout cancels the held request");
assert.deepEqual([...heldReports.keys()], ["MSFT", "AMD"], "the next symbol takes the freed slot");
assert.equal(researchTimers().length, 2);
(document.body.children.at(-1) as { onclose: () => void }).onclose();
await new Promise(resolve => setTimeout(resolve, 0));
assert.deepEqual(abortedReports, ["AAPL", "MSFT", "AMD"]);
assert.equal(researchTimers().length, 0);
assert.equal(heldReports.size, 0);
assert.deepEqual(peerReads, ["AAPL", "MSFT", "AMD"], "closing cancels pending symbols before fetch");
peerReads.length = 0;
fakeNow = Date.now();
peerButton.onclick();
await new Promise(resolve => setTimeout(resolve, 0));
assert.deepEqual(peerReads, ["AAPL", "MSFT"], "closing releases both research slots");
fakeNow += 30_000;
heldReports.get("MSFT")!();
await new Promise(resolve => setTimeout(resolve, 0));
assert.deepEqual(peerReads, ["AAPL", "MSFT", "AMD"], "keep reading when one provider is slow");
heldReports.get("AAPL")!();
await new Promise(resolve => setTimeout(resolve, 0));
fakeNow += 30_000;
heldReports.get("AMD")!();
heldReports.get("GOOG")!();
await new Promise(resolve => setTimeout(resolve, 0));
assert.deepEqual(peerReads, ["AAPL", ...extra.slice(0, 5)], "the last pair is still admitted after 60 s of queued work");
fakeNow = undefined;
assert.deepEqual(Array.from(peerCompanies, c => c.symbol), ["AAPL", ...extra.slice(0, 4)],
  "preserve the selected order and omit failed reads");
const peerBasis = (symbol: string, name: string) => peerCompanies.find(c => c.symbol === symbol)!
  .metrics.find(metric => metric.name === name)!.basis;
assert.notEqual(peerBasis("AAPL", "fcf_yield"), peerBasis("MSFT", "fcf_yield"), "missing quote dates are not a match");
assert.equal(peerBasis("AMD", "fcf_yield"), peerBasis("GOOG", "fcf_yield"));
assert.notEqual(peerBasis("AAPL", "gross_margin"), peerBasis("MSFT", "gross_margin"));
clickRow("button[data-select]", { select: extra[5] });
assert.doesNotMatch(JSON.stringify(byId("watch-compare").children), /基本面对比/);
fundAndAdvisor.splice(-extra.length);
fundAndAdvisor[0].trend = origTrend;
fundAndAdvisor.pop();

const clearCompareBtn = { dataset: { compareClear: "1" } };
for (const listener of byId("watch-compare").listeners.get("click") ?? []) {
  listener({ target: { closest: (sel: string) => (sel === "button[data-compare-clear]" ? clearCompareBtn : null) } });
}
assert.equal(byId("watch-compare").hidden, true, "clearing selection hides compare bar");

fakeNow = Date.now();
digest = { expiresAt: new Date(fakeNow + 60000).toISOString(), items: [{ symbol: "TIAA001001", kind: "invalidated", summary: "回款条件未达标", source: "季报", asOf: "2026-10-30T01:00:00Z" }] };
await refresh();
const focusText = JSON.stringify(byId("watch-focus").children);
assert(focusText.includes("逻辑失效") && focusText.indexOf("回款条件未达标") < focusText.indexOf("触达"));
fakeNow += 61000;
assert(expiryTimer);
expiryTimer();
assert(!JSON.stringify(byId("watch-focus").children).includes("回款条件未达标"));
assert.match(byId("digest-status").textContent, /过期/);
await refresh();
assert.match(byId("digest-status").textContent, /过期/, "late snapshot cannot revive an expired digest");
fakeNow = undefined;
for (const listener of windowListeners.get("message") ?? []) {
  listener({ origin: "http://dashboard.local", source: window, data: { type: "stock-analysis:theme", scheme: "dark", draft: true } });
}
clickRow("button[data-analyze]", { analyze: "018147", mode: "thesis" });
assert.match(JSON.stringify(postedMessages.at(-1)), /thesis-review/);

// Empty-state preset button adds preset symbols via /api/watchlist.
const presetBtn = { dataset: { preset: "cn-core" } };
for (const listener of byId("rows").listeners.get("click") ?? []) {
  listener({ target: { closest: (sel: string) => (sel === "button[data-preset]" ? presetBtn : null) } });
}
await new Promise(resolve => setTimeout(resolve, 10));
assert.deepEqual(writeCalls.at(-1), { op: "add", symbols: ["600519", "300750", "510300"] }, "empty-state preset imports symbols");

// Sankey pure geometry & label wrapping invariants (no ribbon overflow, no sub-segment overlap, no duplicate opex)
{
  const { canRenderSankey, layoutSankey, wrapLabel } = await import("../dashboard/web/sankey.js");

  // 1. CJK & multi-word Latin wrapping keep line 1 intact (no mid-text dropped characters or line-1 ellipsis)
  const cjkRaw = "高端新能源汽车动力电池系统集成业务";
  const wrappedCjk = wrapLabel(cjkRaw, 100);
  assert.equal(wrappedCjk.length, 2, "long CJK label wraps into 2 lines instead of overflowing");
  assert.ok(!wrappedCjk[0].endsWith("…"), "CJK line 1 must not truncate or drop middle characters");
  assert.ok(cjkRaw.startsWith(wrappedCjk[0] + wrappedCjk[1].replace(/…$/, "")), "wrapped CJK lines are a contiguous prefix");

  const latinRaw = "Data Center Compute and Networking";
  const wrappedLatin = wrapLabel(latinRaw, 114);
  assert.equal(wrappedLatin.length, 2);
  assert.ok(!wrappedLatin[0].endsWith("…"), "multi-word Latin line 1 must not truncate mid-word");
  assert.ok(latinRaw.startsWith(`${wrappedLatin[0]} ${wrappedLatin[1].replace(/…$/, "")}`));

  // Spaced label whose first token alone exceeds maxPx falls back to character split without dropping middle chars
  const longFirstRaw = "新能源汽车动力电池系统 业务";
  const wrappedLongFirst = wrapLabel(longFirstRaw, 100);
  assert.equal(wrappedLongFirst.length, 2);
  assert.ok(!wrappedLongFirst[0].endsWith("…"), "oversized first token falls back to contiguous wrap");
  assert.ok(longFirstRaw.startsWith(wrappedLongFirst[0] + wrappedLongFirst[1].replace(/…$/, "")));

  // 2. Unbalanced operating credits (operating_income + opex > gross_profit) must fall back instead of hiding income
  const unbalancedOpCredit = {
    date: "2025-12-31",
    label: "2025年报",
    revenue: 200,
    revenue_yoy: 10,
    cost_of_revenue: 100,
    cost_pct: 50,
    gross_profit: 100,
    gross_margin: 50,
    gross_yoy: 12,
    opex_items: [{ key: "sales", label: "销售费用", amount: 50, pct: 25, yoy: 5 }],
    operating_expense: 50,
    operating_income: 90, // 90 + 50 = 140 > gross 100
    operating_margin: 45,
    operating_yoy: 15,
    tax: 15,
    tax_pct: 7.5,
    interest: null,
    interest_pct: null,
    other_net: 0,
    net_income: 75,
    net_margin: 37.5,
    net_income_yoy: 18,
    is_financial_like: false,
    segments: [],
    segments_note: null,
    segments_exact: false,
    can_sankey: true,
    non_sankey_reason: null,
  };
  assert.equal(canRenderSankey(unbalancedOpCredit), false, "unbalanced operating credit routes to fallback");

  // 2b. Profit-material other_net (<0.2% of revenue, >1% of net income) is preserved for both + and - reconciliation
  const lowMarginOtherIn = layoutSankey(
    {
      date: "2025-12-31", label: "2025年报", revenue: 1e9, revenue_yoy: 5,
      cost_of_revenue: 900e6, cost_pct: 90, gross_profit: 100e6, gross_margin: 10, gross_yoy: 4,
      opex_items: [{ key: "sga", label: "销售及管理", amount: 90e6, pct: 9, yoy: 3 }],
      operating_expense: 90e6, operating_income: 10e6, operating_margin: 1, operating_yoy: 2,
      tax: 0, tax_pct: 0, interest: null, interest_pct: null, other_net: 1.5e6,
      net_income: 11.5e6, net_margin: 1.15, net_income_yoy: 6, is_financial_like: false,
      segments: [], segments_note: null, segments_exact: false, can_sankey: true, non_sankey_reason: null,
    },
    "USD",
  );
  assert.ok(lowMarginOtherIn.nodes.some(n => n.id === "other-in" && n.amount === 1.5e6), "preserves profit-material +other_net");

  const lowMarginOtherOut = layoutSankey(
    {
      date: "2025-12-31", label: "2025年报", revenue: 1e9, revenue_yoy: 5,
      cost_of_revenue: 900e6, cost_pct: 90, gross_profit: 100e6, gross_margin: 10, gross_yoy: 4,
      opex_items: [{ key: "sga", label: "销售及管理", amount: 90e6, pct: 9, yoy: 3 }],
      operating_expense: 90e6, operating_income: 10e6, operating_margin: 1, operating_yoy: 2,
      tax: 0, tax_pct: 0, interest: null, interest_pct: null, other_net: -1.5e6,
      net_income: 8.5e6, net_margin: 0.85, net_income_yoy: -4, is_financial_like: false,
      segments: [], segments_note: null, segments_exact: false, can_sankey: true, non_sankey_reason: null,
    },
    "USD",
  );
  assert.ok(lowMarginOtherOut.nodes.some(n => n.id === "other-out" && n.amount === 1.5e6), "preserves profit-material -other_net");

  const lowMarginZeroOther = layoutSankey(
    {
      date: "2025-12-31", label: "2025年报", revenue: 1e9, revenue_yoy: 5,
      cost_of_revenue: 900e6, cost_pct: 90, gross_profit: 100e6, gross_margin: 10, gross_yoy: 4,
      opex_items: [{ key: "sga", label: "销售及管理", amount: 90e6, pct: 9, yoy: 3 }],
      operating_expense: 90e6, operating_income: 10e6, operating_margin: 1, operating_yoy: 2,
      tax: 0, tax_pct: 0, interest: null, interest_pct: null, other_net: 0,
      net_income: 10e6, net_margin: 1, net_income_yoy: 2, is_financial_like: false,
      segments: [], segments_note: null, segments_exact: false, can_sankey: true, non_sankey_reason: null,
    },
    "USD",
  );
  assert.equal(lowMarginZeroOther.nodes.some(n => n.id === "other-in" || n.id === "other-out"), false, "zero other_net control omits other nodes");

  // Ultra-thin margin (rev=10B, op=10M, other_net=1.5M, net=11.5M) keeps both other-in node and ribbon
  const ultraThinOtherIn = layoutSankey(
    {
      date: "2025-12-31", label: "2025年报", revenue: 10e9, revenue_yoy: 5,
      cost_of_revenue: 9.8e9, cost_pct: 98, gross_profit: 200e6, gross_margin: 2, gross_yoy: 4,
      opex_items: [{ key: "sga", label: "销售及管理", amount: 190e6, pct: 1.9, yoy: 3 }],
      operating_expense: 190e6, operating_income: 10e6, operating_margin: 0.1, operating_yoy: 2,
      tax: 0, tax_pct: 0, interest: null, interest_pct: null, other_net: 1.5e6,
      net_income: 11.5e6, net_margin: 0.115, net_income_yoy: 6, is_financial_like: false,
      segments: [], segments_note: null, segments_exact: false, can_sankey: true, non_sankey_reason: null,
    },
    "USD",
  );
  assert.ok(ultraThinOtherIn.nodes.some(n => n.id === "other-in" && n.amount === 1.5e6), "ultra-thin margin preserves other-in node");
  assert.ok(ultraThinOtherIn.ribbons.some(r => r.from === "other-in" && r.to === "net"), "ultra-thin margin preserves other-in ribbon");

  // 3. Single un-itemized generic "opex" must NOT create a redundant 1-to-1 child node
  const bankLayout = layoutSankey(
    {
      date: "2025-12-31",
      label: "2025年报",
      revenue: 500,
      revenue_yoy: 5,
      cost_of_revenue: null,
      cost_pct: null,
      gross_profit: null,
      gross_margin: null,
      gross_yoy: null,
      opex_items: [{ key: "opex", label: "营业费用", amount: 180, pct: 36, yoy: null }],
      operating_expense: 180,
      operating_income: 320,
      operating_margin: 64,
      operating_yoy: 4,
      tax: 60,
      tax_pct: 12,
      interest: null,
      interest_pct: null,
      other_net: 0,
      net_income: 260,
      net_margin: 52,
      net_income_yoy: 4,
      is_financial_like: true,
      segments: [],
      segments_note: null,
      segments_exact: false,
      can_sankey: true,
      non_sankey_reason: null,
    },
    "CNY",
  );
  assert.equal(bankLayout.nodes.filter(n => n.label === "营业费用").length, 1, "no duplicate 营业费用 -> 营业费用 nodes");

  // 4. Non-operating-dominated period (other_net > net_income / tax > operating_income) falls back,
  //    while balanced large other-in + two-parent 2-level sub-segments keeps clean vertical separation
  const unbalancedNonOp = {
    date: "2025-12-31", label: "2025年报", revenue: 100, revenue_yoy: 10,
    cost_of_revenue: 50, cost_pct: 50, gross_profit: 50, gross_margin: 50, gross_yoy: 10,
    opex_items: [{ key: "rd", label: "研发费用", amount: 40, pct: 40, yoy: 0 }],
    operating_expense: 40, operating_income: 10, operating_margin: 10, operating_yoy: 0,
    tax: 20, tax_pct: 20, interest: null, interest_pct: null, other_net: 50,
    net_income: 40, net_margin: 40, net_income_yoy: 20, is_financial_like: false,
    segments: [], segments_note: null, segments_exact: false, can_sankey: true, non_sankey_reason: null,
  };
  assert.equal(canRenderSankey(unbalancedNonOp), false, "non-operating gain exceeding net income routes to fallback");

  const balancedTwoParent = layoutSankey(
    {
      date: "2025-12-31",
      label: "2025年报",
      revenue: 100,
      revenue_yoy: 10,
      cost_of_revenue: 30,
      cost_pct: 30,
      gross_profit: 70,
      gross_margin: 70,
      gross_yoy: 10,
      opex_items: [{ key: "rd", label: "研发费用", amount: 20, pct: 20, yoy: 0 }],
      operating_expense: 20,
      operating_income: 50,
      operating_margin: 50,
      operating_yoy: 8,
      tax: 10,
      tax_pct: 10,
      interest: null,
      interest_pct: null,
      other_net: 20,
      net_income: 60,
      net_margin: 60,
      net_income_yoy: 20,
      is_financial_like: false,
      segments: [
        {
          name: "Cloud",
          amount: 60,
          pct: 60,
          yoy: 20,
          children: [
            { name: "Compute", amount: 40, pct: 40, yoy: 25 },
            { name: "Storage", amount: 20, pct: 20, yoy: 10 },
          ],
        },
        {
          name: "Devices",
          amount: 40,
          pct: 40,
          yoy: 5,
          children: [
            { name: "Phones", amount: 25, pct: 25, yoy: 6 },
            { name: "Tablets", amount: 15, pct: 15, yoy: 4 },
          ],
        },
      ],
      segments_note: null,
      segments_exact: true,
      can_sankey: true,
      non_sankey_reason: null,
    },
    "USD",
  );
  const otherInNode = balancedTwoParent.nodes.find(n => n.id === "other-in")!;
  const opNode = balancedTwoParent.nodes.find(n => n.id === "operating")!;
  assert.ok(otherInNode.y + otherInNode.h < opNode.y, "large other-in bar stays strictly above Operating profit");
  const subNodes = balancedTwoParent.nodes.filter(n => n.id.includes("-sub-")).sort((a, b) => a.y - b.y);
  assert.equal(subNodes.length, 4);
  for (let i = 1; i < subNodes.length; i++) {
    assert.ok(subNodes[i].y >= subNodes[i - 1].y + subNodes[i - 1].h + 10, "two-parent sub-segments must not overlap");
  }

  // 5. Small (<10%) segment WITH children must stay in xSeg column (never stagger left onto xSub)
  const smallParentWithKids = layoutSankey(
    {
      date: "2025-12-31",
      label: "2025年报",
      revenue: 1000,
      revenue_yoy: 10,
      cost_of_revenue: 400,
      cost_pct: 40,
      gross_profit: 600,
      gross_margin: 60,
      gross_yoy: 10,
      opex_items: [{ key: "rd", label: "研发费用", amount: 100, pct: 10, yoy: 5 }],
      operating_expense: 100,
      operating_income: 500,
      operating_margin: 50,
      operating_yoy: 10,
      tax: 100,
      tax_pct: 10,
      interest: null,
      interest_pct: null,
      other_net: 0,
      net_income: 400,
      net_margin: 40,
      net_income_yoy: 10,
      is_financial_like: false,
      segments: [
        { name: "Core", amount: 850, pct: 85, yoy: 10 },
        { name: "Other", amount: 80, pct: 8, yoy: 5 },
        {
          name: "Cloud",
          amount: 70,
          pct: 7,
          yoy: 30,
          children: [
            { name: "IaaS", amount: 45, pct: 4.5, yoy: 35 },
            { name: "SaaS", amount: 25, pct: 2.5, yoy: 20 },
          ],
        },
      ],
      segments_note: null,
      segments_exact: true,
      can_sankey: true,
      non_sankey_reason: null,
    },
    "USD",
  );
  const cloudParent = smallParentWithKids.nodes.find(n => n.label === "Cloud")!;
  const otherSeg = smallParentWithKids.nodes.find(n => n.label === "Other")!;
  const iaasKid = smallParentWithKids.nodes.find(n => n.label === "IaaS")!;
  assert.ok(cloudParent.x - (iaasKid.x + iaasKid.w) >= 120, "small parent with sub-segments keeps full label clearance from xSub");
  assert.ok(iaasKid.y > otherSeg.y + otherSeg.h, "sub-segments below an earlier staggered segment do not overlap it");

  // 6. Compressing >5 OpEx items when `other_opex` is already in top 4 produces only one "其他营业费用" bar,
  //    and zero-OpEx statements still place Cost of revenue below all finalOutflows (tax/interest/other-out).
  const manyOpex = layoutSankey(
    {
      date: "2025-12-31", label: "2025年报", revenue: 1000, revenue_yoy: 10, cost_of_revenue: 300, cost_pct: 30,
      gross_profit: 700, gross_margin: 70, gross_yoy: 10,
      opex_items: [
        { key: "sales", label: "销售费用", amount: 120, pct: 12, yoy: 5 },
        { key: "other_opex", label: "其他营业费用", amount: 100, pct: 10, yoy: null },
        { key: "admin", label: "管理费用", amount: 80, pct: 8, yoy: 2 },
        { key: "rd", label: "研发费用", amount: 60, pct: 6, yoy: 10 },
        { key: "operate_tax", label: "税金及附加", amount: 40, pct: 4, yoy: 3 },
        { key: "finance", label: "财务费用", amount: 20, pct: 2, yoy: 1 },
      ],
      operating_expense: 420, operating_income: 280, operating_margin: 28, operating_yoy: 5,
      tax: 50, tax_pct: 5, interest: null, interest_pct: null, other_net: 0, net_income: 230, net_margin: 23, net_income_yoy: 5,
      is_financial_like: false, segments: [], segments_note: null, segments_exact: false, can_sankey: true, non_sankey_reason: null,
    },
    "CNY",
  );
  assert.equal(manyOpex.nodes.filter(n => n.label === "其他营业费用").length, 1, "no duplicate 其他营业费用 bars");

  const zeroOpexMultiOut = layoutSankey(
    {
      date: "2025-12-31", label: "2025年报", revenue: 1000, revenue_yoy: 5, cost_of_revenue: 700, cost_pct: 70,
      gross_profit: 300, gross_margin: 30, gross_yoy: 5, opex_items: [], operating_expense: null,
      operating_income: 300, operating_margin: 30, operating_yoy: 5,
      tax: 80, tax_pct: 8, interest: 60, interest_pct: 6, other_net: -50, net_income: 110, net_margin: 11, net_income_yoy: 5,
      is_financial_like: false, segments: [], segments_note: null, segments_exact: false, can_sankey: true, non_sankey_reason: null,
    },
    "USD",
  );
  const costNode = zeroOpexMultiOut.nodes.find(n => n.id === "cost")!;
  const lowestOutflow = Math.max(...zeroOpexMultiOut.nodes.filter(n => ["tax", "interest", "other-out"].includes(n.id)).map(n => n.y + n.h));
  assert.ok(costNode.y > lowestOutflow, "cost node stays below right-side outflows even when opex_items is empty");

  // 7. Low-margin company (e.g. 7.5% GM, 4% OpM, 3.5% OpEx) keeps Operating profit and Operating costs labels clear,
  //    and medium 12%-15% wrapped segments maintain >= 66px vertical stride so 4-line labels never overlap.
  const lowMarginAndMediumSegs = layoutSankey(
    {
      date: "2025-12-31", label: "2025年报", revenue: 1000, revenue_yoy: 12,
      cost_of_revenue: 925, cost_pct: 92.5, gross_profit: 75, gross_margin: 7.5, gross_yoy: 10,
      opex_items: [
        { key: "rd", label: "研发费用", amount: 20, pct: 2.0, yoy: 8 },
        { key: "admin", label: "管理费用", amount: 15, pct: 1.5, yoy: 4 },
      ],
      operating_expense: 35, operating_income: 40, operating_margin: 4.0, operating_yoy: 15,
      tax: 8, tax_pct: 0.8, interest: null, interest_pct: null, other_net: 0,
      net_income: 32, net_margin: 3.2, net_income_yoy: 14, is_financial_like: false,
      segments: [
        { name: "云计算与人工智能数据中心服务器整机业务", amount: 400, pct: 40, yoy: 20 },
        { name: "通信及移动网络设备高端精密制造业务板块", amount: 150, pct: 15, yoy: 5 },
        { name: "精密机构件与智能终端核心组件研发生产", amount: 150, pct: 15, yoy: 4 },
        { name: "工业互联网与智能制造自动化系统解决方", amount: 150, pct: 15, yoy: 6 },
        { name: "其他高端制造与全球数字化供应链服务项", amount: 150, pct: 15, yoy: 3 },
      ],
      segments_note: "按产品分类（2025-12-31）", segments_exact: true, can_sankey: true, non_sankey_reason: null,
    },
    "CNY",
  );
  const lowOp = lowMarginAndMediumSegs.nodes.find(n => n.id === "operating")!;
  const lowOpex = lowMarginAndMediumSegs.nodes.find(n => n.id === "opex-total")!;
  const lowOpLabelBottom = lowOp.y + lowOp.h / 2 + 22.5 + 4; // 3-line half height + 4px backdrop padding
  const lowOpexLabelTop = lowOpex.y + lowOpex.h / 2 - 22.5 + (lowOpex.labelYOffset ?? 0);
  assert.ok(lowOpexLabelTop >= lowOpLabelBottom + 4, "low-margin Operating profit and Operating costs labels do not overlap");

  assert.match(lowMarginAndMediumSegs.nodes.find(n => n.id === "gross")!.sub, /毛利率/);
  assert.match(lowMarginAndMediumSegs.nodes.find(n => n.id === "net")!.sub, /净利率/);
  const medSegs = lowMarginAndMediumSegs.nodes.filter(n => n.id.startsWith("seg-")).sort((a, b) => a.y - b.y);
  for (let i = 1; i < medSegs.length; i++) {
    const prevCenter = medSegs[i - 1].y + medSegs[i - 1].h / 2;
    const curCenter = medSegs[i].y + medSegs[i].h / 2;
    assert.ok(curCenter - prevCenter >= 70, "medium 2-line wrapped segments preserve >= 70px center-to-center clearance");
  }

  // 8. 2D bounding-box check on stress layouts: low-margin net->tax, 23.5% SG&A + 2% R&D, wrapped 24%+2% sub-segments,
  //    and low-margin Operating profit + positive other-in must have zero vertical label overlap within the same column.
  const boxOf = (n: (typeof lowMarginAndMediumSegs.nodes)[number]) => {
    const lines = wrapLabel(n.label, n.maxLabelPx).length + 1 + (n.sub ? 1 : 0);
    const half = (lines * 15) / 2 + (n.backdrop ? 4 : 0);
    const cy = n.y + n.h / 2 + (n.labelYOffset ?? 0);
    return { top: cy - half, bottom: cy + half };
  };
  const assertNoColumnLabelOverlap = (layout: typeof lowMarginAndMediumSegs, ids: string[], msg: string) => {
    const list = ids.map(id => layout.nodes.find(n => n.id === id)!).sort((a, b) => boxOf(a).top - boxOf(b).top);
    for (let i = 1; i < list.length; i++) {
      assert.ok(boxOf(list[i]).top >= boxOf(list[i - 1]).bottom + 4, `${msg} (${list[i - 1].id} vs ${list[i].id})`);
    }
  };
  const stressRightAndKids = layoutSankey(
    {
      date: "2025-12-31", label: "2025年报", revenue: 1000, revenue_yoy: 8,
      cost_of_revenue: 700, cost_pct: 70, gross_profit: 300, gross_margin: 30, gross_yoy: 6,
      opex_items: [
        { key: "sga", label: "销售及管理", amount: 235, pct: 23.5, yoy: 5 },
        { key: "rd", label: "研发费用", amount: 20, pct: 2.0, yoy: 10 },
      ],
      operating_expense: 255, operating_income: 34, operating_margin: 3.4, operating_yoy: 4,
      tax: 8, tax_pct: 0.8, interest: null, interest_pct: null, other_net: 9, other_net_yoy: 20,
      net_income: 35, net_margin: 3.5, net_income_yoy: 10, is_financial_like: false,
      segments: [
        { name: "Retail", amount: 740, pct: 74, yoy: 5 },
        {
          name: "Cloud Platform", amount: 260, pct: 26, yoy: 20,
          children: [
            { name: "Cloud Infrastructure Services", amount: 240, pct: 24, yoy: 22 },
            { name: "Managed Security Operations", amount: 20, pct: 2, yoy: 15 },
          ],
        },
      ],
      segments_note: null, segments_exact: true, can_sankey: true, non_sankey_reason: null,
    },
    "USD",
  );
  assertNoColumnLabelOverlap(stressRightAndKids, ["net", "tax", "opex-sga", "opex-rd"], "right column labels never overlap");
  assertNoColumnLabelOverlap(stressRightAndKids, ["seg-1-sub-0", "seg-1-sub-1"], "wrapped 2-level sub-segment labels never overlap");
  const stressOther = stressRightAndKids.nodes.find(n => n.id === "other-in")!;
  const stressOp = stressRightAndKids.nodes.find(n => n.id === "operating")!;
  assert.ok(boxOf(stressOther).bottom <= boxOf(stressOp).top - 4, "other-in label stays cleanly above Operating profit backdrop");
}

// Interactive UI flows for renderSankeyPanel (loss fallback with exact segments + sibling prefetch fail/retry)
// and showMarketCalendar (day selection, category auto-fallback, unlock vs mixed table, study prompt closes modal)
{
  type MockEl = Omit<ReturnType<typeof element>, "setAttribute"> & {
    tagName?: string;
    type?: string;
    attrs: Record<string, string>;
    onclick?: (() => void) | null;
    onclose?: (() => void) | null;
    childElementCount: number;
    setAttribute(k: string, v: string): void;
  };
  function makeDomEl(tag = "div"): MockEl {
    const attrs: Record<string, string> = {};
    const node: MockEl = {
      ...element(),
      tagName: tag.toUpperCase(),
      attrs,
      onclick: null,
      onclose: null,
      get childElementCount() { return this.children.length; },
      setAttribute(k: string, v: string) { attrs[k] = String(v); },
      focus() { uiDoc.activeElement = this; },
      replaceChildren(...nodes: unknown[]) {
        if (uiDoc.activeElement && walk(this).includes(uiDoc.activeElement) && uiDoc.activeElement !== this) {
          uiDoc.activeElement = null;
        }
        this.children.length = 0;
        this.children.push(...nodes);
      },
      remove() {
        const idx = uiDoc.body.children.indexOf(this);
        if (idx >= 0) uiDoc.body.children.splice(idx, 1);
      },
      close() {
        this.hidden = true;
        this.onclose?.();
      },
    };
    return node;
  }
  const uiDocListeners = new Map<string, Array<(e: unknown) => void>>();
  const uiApp = makeDomEl("div");
  uiApp.className = "app";
  const uiBody = makeDomEl("body");
  uiBody.append(uiApp);
  const uiDoc = {
    body: uiBody,
    activeElement: null as MockEl | null,
    createElement: (tag: string) => makeDomEl(tag),
    createElementNS: (_ns: string, tag: string) => makeDomEl(tag),
    querySelector: (selector: string) => selector === ".app" ? uiApp : null,
    getElementById: () => null,
    addEventListener(type: string, fn: (e: unknown) => void) {
      uiDocListeners.set(type, [...(uiDocListeners.get(type) ?? []), fn]);
    },
    removeEventListener(type: string, fn: (e: unknown) => void) {
      uiDocListeners.set(type, (uiDocListeners.get(type) ?? []).filter(f => f !== fn));
    },
  };
  const walk = (root: MockEl): MockEl[] => {
    const out: MockEl[] = [root];
    for (const ch of root.children as MockEl[]) out.push(...walk(ch));
    return out;
  };

  let failQuarterly = true;
  const mockCalendarPayload = {
    start_date: "2026-12-28",
    end_date: "2027-01-03",
    total_events: 2,
    days: [
      { date: "2026-12-28", day: 28, weekday: "一", is_today: true, count: 1 },
      { date: "2026-12-29", day: 29, weekday: "二", is_today: false, count: 1 },
    ],
    events: [
      {
        date: "2026-12-28",
        category: "unlock",
        symbol: "301526",
        name: "国际复材",
        title: "首发原股东限售股份",
        detail: "首发原股东限售股份 · 236,648.51万股 · 约368.94亿",
        shares_wan: 236648.51,
        market_cap_cny: 36_893_503_098.75,
        total_ratio_pct: 62.76,
        status: "解禁",
        source: "东方财富",
        in_watchlist: true,
      },
      {
        date: "2026-12-29",
        category: "dividend",
        symbol: "600278",
        name: "东方创业",
        title: "除权除息",
        detail: "10派0.24元(含税)",
        status: "除权除息",
        source: "东方财富",
        in_watchlist: false,
      },
    ],
    warnings: [],
  };

  const sankeyBundle = await build({
    entryPoints: ["dashboard/web/sankey.ts"],
    bundle: true,
    format: "iife",
    globalName: "SankeyUI",
    write: false,
  });
  const calBundle = await build({
    entryPoints: ["dashboard/web/calendar.ts"],
    bundle: true,
    format: "iife",
    globalName: "CalUI",
    write: false,
  });

  const uiCtx = vm.createContext({
    document: uiDoc,
    AbortController,
    AbortSignal,
    URLSearchParams,
    encodeURIComponent,
    setTimeout,
    clearTimeout,
    fetch: async (url: string) => {
      if (url.includes("freq=quarterly")) {
        if (failQuarterly) return { ok: false, status: 504, json: async () => ({ error: "timeout" }) };
        return {
          ok: true,
          status: 200,
          json: async () => ({
            symbol: "LOSS",
            freq: "quarterly",
            currency: "USD",
            source: "yfinance",
            warnings: [],
            periods: [{
              date: "2026-09-30", label: "2026 Q3", revenue: 100, revenue_yoy: 5, cost_of_revenue: 60, cost_pct: 60,
              gross_profit: 40, gross_margin: 40, gross_yoy: 5, opex_items: [], operating_expense: 50,
              operating_income: -10, operating_margin: -10, operating_yoy: null, tax: 0, tax_pct: null,
              interest: null, interest_pct: null, other_net: 0, net_income: -10, net_margin: -10, net_income_yoy: null,
              is_financial_like: false, segments: [], segments_note: null, segments_exact: false,
              can_sankey: false, non_sankey_reason: "当期净利润为亏损",
            }],
          }),
        };
      }
      if (url.includes("/api/calendar")) {
        return { ok: true, status: 200, json: async () => mockCalendarPayload };
      }
      return { ok: false, status: 404, json: async () => ({ error: "not found" }) };
    },
  });
  vm.runInContext(sankeyBundle.outputFiles[0].text, uiCtx);
  vm.runInContext(calBundle.outputFiles[0].text, uiCtx);

  // Test renderSankeyPanel: loss period with segments_exact=true still shows "主营构成参考", and retry chip recovers quarterly
  const sankeyPanel = makeDomEl("div");
  const lossInitial = {
    symbol: "LOSS",
    freq: "annual",
    currency: "USD",
    source: "yfinance",
    warnings: [],
    periods: [{
      date: "2025-12-31", label: "2025 年报", revenue: 1000, revenue_yoy: 10, cost_of_revenue: 700, cost_pct: 70,
      gross_profit: 300, gross_margin: 30, gross_yoy: 5, opex_items: [{ key: "rd", label: "研发费用", amount: 500, pct: 50, yoy: 20 }],
      operating_expense: 500, operating_income: -200, operating_margin: -20, operating_yoy: null,
      tax: 0, tax_pct: null, interest: null, interest_pct: null, other_net: 0, net_income: -210, net_margin: -21, net_income_yoy: null,
      is_financial_like: false,
      segments: [{ name: "Cloud", amount: 600, pct: null, yoy: 20 }, { name: "Hardware", amount: 300, pct: null, yoy: -5 }],
      segments_note: "业务分部（StockAnalysis / 财报披露）",
      segments_exact: true,
      can_sankey: false,
      non_sankey_reason: "当期净利润为亏损，已切换为收支对照条形图",
    }],
  };
  (uiCtx as unknown as { SankeyUI: { renderSankeyPanel: (...a: unknown[]) => void } }).SankeyUI.renderSankeyPanel(
    sankeyPanel, "LOSS", lossInitial, new AbortController().signal, () => {},
  );
  await new Promise(resolve => setTimeout(resolve, 15));
  const sankeyTexts = walk(sankeyPanel).map(n => n.textContent);
  assert.ok(sankeyTexts.includes("主营构成参考"), "loss fallback preserves exact segments section");
  assert.ok(sankeyTexts.includes("Cloud") && sankeyTexts.includes("Hardware"));
  assert.ok(sankeyTexts.includes("业务收入明细") && sankeyTexts.includes("+20.00%"));
  // Even when pct is null, reference segment bars scale proportionally by amount (600 -> 100%, 300 -> 50%)
  const segSection = walk(sankeyPanel).find(n => n.className === "sankey-segments")!;
  const segFillWidths = walk(segSection)
    .filter(n => n.className === "sankey-bar-fill")
    .map(n => (n.style as unknown as { width?: string }).width);
  assert.deepEqual(segFillWidths, ["100%", "50%"], "reference segment bars scale by amount when pct is null");
  const footNote = walk(sankeyPanel).find(n => n.className === "sankey-foot-bar")!;
  assert.doesNotMatch(JSON.stringify(walk(footNote).map(n => n.textContent)), /StockAnalysis/, "footer omits orphaned segment note on fallback");
  const retryBtn = walk(sankeyPanel).find(n => n.textContent === "重试加载")!;
  assert.ok(retryBtn, "failed quarterly prefetch renders retry button");
  // Keyboard-activating Retry removes the Retry button; focus must move to the active period chip
  // and remain on its replacement after prefetch completes (assert strict DOM object identity).
  retryBtn.focus();
  failQuarterly = false;
  retryBtn.onclick?.();
  const activeAfterRetryClick = walk(sankeyPanel).find(n => n.dataset.chipKey === "annual:2025-12-31")!;
  assert.equal(uiDoc.activeElement, activeAfterRetryClick, "removing Retry button moves focus to active period chip");
  await new Promise(resolve => setTimeout(resolve, 15));
  assert.ok(walk(sankeyPanel).some(n => n.textContent === "Q3"), "clicking retry loads quarterly chips");
  const activeAfterPrefetch = walk(sankeyPanel).find(n => n.dataset.chipKey === "annual:2025-12-31")!;
  assert.notEqual(activeAfterPrefetch, activeAfterRetryClick, "prefetch rebuilt the period strip");
  assert.equal(uiDoc.activeElement, activeAfterPrefetch, "prefetch rebuild restores focus to the replacement active chip");
  // Activating Q3 chip restores focus to the newly rendered Q3 replacement button
  const q3Chip = walk(sankeyPanel).find(n => n.dataset.chipKey === "quarterly:2026-09-30")!;
  q3Chip.focus();
  q3Chip.onclick?.();
  const q3ChipAfter = walk(sankeyPanel).find(n => n.dataset.chipKey === "quarterly:2026-09-30")!;
  assert.notEqual(q3ChipAfter, q3Chip);
  assert.equal(uiDoc.activeElement, q3ChipAfter, "activating period chip focuses replacement Q3 button");

  // Test showMarketCalendar: full subpage navigation, focus preservation on day/category switch, unlock vs mixed table, study/back/Escape return
  const asked: string[] = [];
  const calApi = uiCtx as unknown as { CalUI: { showMarketCalendar: (cb: (p: string) => void) => void } };
  calApi.CalUI.showMarketCalendar(prompt => asked.push(prompt));
  await new Promise(resolve => setTimeout(resolve, 15));
  assert.equal(uiApp.hidden, true, "opening calendar subpage hides main .app");
  const calPage = uiDoc.body.children.at(-1) as MockEl;
  assert.ok(calPage.className.includes("fin-page"), "calendar renders as full .fin-page subpage");
  const watchTab = walk(calPage).find(n => n.dataset.calCat === "watchlist")!;
  assert.equal(watchTab.attrs["aria-pressed"], "true", "select the watched events first");
  assert.ok(walk(calPage).some(n => n.textContent === "1 项"));
  walk(calPage).find(n => n.dataset.calCat === "unlock")!.onclick?.();
  assert.ok(walk(calPage).some(n => n.textContent === "占总股本"), "unlock view shows unlock-specific columns");
  // Switch to Day 2 (only dividend event) -> day button node is kept in place (focus preserved) & category falls back to dividend
  const dayButtons = walk(calPage).filter(n => n.className.includes("cal-day"));
  assert.equal(dayButtons.length, 2);
  dayButtons[1].focus();
  dayButtons[1].onclick?.();
  assert.equal(uiDoc.activeElement, dayButtons[1], "switching calendar day preserves keyboard focus on day button");
  assert.ok(walk(calPage).some(n => n.textContent === "10派0.24元(含税)"), "switching day auto-switches category to dividend");
  // Activating category filter restores focus to the newly rendered replacement category button
  const allCatBtn = walk(calPage).find(n => n.dataset.calCat === "all")!;
  allCatBtn.focus();
  allCatBtn.onclick?.();
  const allCatBtnAfter = walk(calPage).find(n => n.dataset.calCat === "all")!;
  assert.notEqual(allCatBtnAfter, allCatBtn);
  assert.equal(uiDoc.activeElement, allCatBtnAfter, "switching category tab focuses replacement category button");
  // Clicking "研究" returns to main dashboard and emits a prompt referencing the symbol
  const studyBtn = walk(calPage).find(n => n.className === "cal-study-btn")!;
  studyBtn.onclick?.();
  assert.equal(uiApp.hidden, false, "clicking study restores main .app");
  assert.ok(!uiDoc.body.children.includes(calPage), "clicking study removes calendar subpage");
  assert.equal(asked.length, 1);
  assert.match(asked[0], /600278/);

  // Reopen calendar and verify explicit Back button and Escape key return cleanly
  calApi.CalUI.showMarketCalendar(prompt => asked.push(prompt));
  assert.equal(uiApp.hidden, true);
  const calPage2 = uiDoc.body.children.at(-1) as MockEl;
  const backBtn = walk(calPage2).find(n => n.className.includes("fin-back"))!;
  assert.ok(backBtn, "subpage header renders Back button");
  backBtn.onclick?.();
  assert.equal(uiApp.hidden, false, "clicking Back restores main .app");
  assert.ok(!uiDoc.body.children.includes(calPage2), "clicking Back removes subpage");

  calApi.CalUI.showMarketCalendar(prompt => asked.push(prompt));
  const calPage3 = uiDoc.body.children.at(-1) as MockEl;
  for (const fn of [...(uiDocListeners.get("keydown") ?? [])]) {
    fn({ key: "Escape", defaultPrevented: false, isComposing: false, preventDefault() {} });
  }
  assert.equal(uiApp.hidden, false, "Escape restores main .app");
  assert.ok(!uiDoc.body.children.includes(calPage3), "Escape removes subpage");
}

console.log("dsh web: watchlist polling, fund NAV, advisor rows, search, groups, alerts, analyze, undo, UX polish, compare, presets, sankey, and calendar passed");
