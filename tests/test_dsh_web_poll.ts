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
const document = {
  body: element(),
  visibilityState: "visible",
  documentElement: element(),
  getElementById: byId,
  createElement: element,
  createElementNS: element,
  createTextNode: (text: string) => ({ textContent: text }),
  querySelector: (selector: string) => selector === ".quotes thead" ? byId("thead") : element(),
  querySelectorAll: () => [],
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

const ribbon = JSON.stringify(byId("ribbon").children);
assert.equal(byId("ribbon").children.length, 6);
const [cnGroup, hkGroup] = byId("ribbon").children;
assert(JSON.stringify(cnGroup).includes("上涨 190 家"));
assert(JSON.stringify(cnGroup).includes("breadth-bar"));
assert(!JSON.stringify(hkGroup).includes("上涨 190 家"));
assert(ribbon.includes("12,345.67") && ribbon.includes("+1.23%"));
assert(!ribbon.includes("spark"), "market overview stays numeric even when trends are available");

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

console.log("dsh web: watchlist polling, fund NAV, advisor rows, search, groups, alerts, analyze, undo, UX polish, compare and presets passed");
