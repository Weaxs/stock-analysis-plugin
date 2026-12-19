// Dashboard page logic; esbuild compiles it to dist/web/app.js as an IIFE loaded by index.html.
import { $, el, icon, skeleton } from "./dom.js";
import {
  clock,
  currencySymbol,
  dir,
  fixed,
  fmtAmount,
  fmtPct,
  fmtPrice,
  fmtSigned,
  num,
  periodChange,
  priceDigits,
  shortDate,
  stamp,
} from "./format.js";
import { clearDetachedSparkTip, pruneSparkCache, sparkCached } from "./spark.js";
import { api, readJson, writeJson } from "./io.js";
import type {
  Direction,
  IndexRow,
  Numeric,
  Phase,
  PriceAlert,
  PromptMode,
  Quote,
  Region,
  RhythmId,
  SearchHit,
  Sector,
  Slot,
  Snapshot,
  SortKey,
  Stats,
  TrendRow,
  WatchItem,
  WatchRegion,
} from "./types.js";

const POLL_IDLE = 15000;
const POLL_BUSY = 5000;
const CACHE_KEY = "stock-dashboard:v3:snapshot";
const PREF_KEY = "stock-dashboard:v2:prefs";
const CACHE_TTL = 24 * 60 * 60 * 1000;
const REGION_NAMES: Record<Region, string> = { cn: "A股", hk: "港股", us: "美股", jp: "日股", kr: "韩股", tw: "台股" };
const REGIONS = Object.keys(REGION_NAMES) as Region[];
const WATCH_REGION_NAMES: Record<WatchRegion, string> = { ...REGION_NAMES, fund: "场外基金", advisor: "投顾组合" };
const TRADING = new Set(["morning", "afternoon", "intraday"]);
const INTRADAY_RHYTHM = new Set(["morning", "lunch_break", "afternoon", "intraday"]);
const PROMPT_MODES = new Set<PromptMode>(["full", "anomaly", "action"]);
const EMPTY_PRESETS: ReadonlyArray<{ id: string; label: string; symbols: string[] }> = [
  { id: "cn-core", label: "一键体验：A股核心", symbols: ["600519", "300750", "510300"] },
  { id: "hk-us-tech", label: "港美科技", symbols: ["00700.HK", "AAPL", "NVDA"] },
  { id: "broad-etf", label: "主要宽基", symbols: ["510300", "159915", "sh000001"] },
];
const escapeCssAttr = (value: string) =>
  typeof CSS !== "undefined" && typeof CSS.escape === "function" ? CSS.escape(value) : value.replace(/["\\]/g, "\\$&");

function fmtCurrencyPrice(value: Numeric, ccy: string, digits: number): string {
  return num(value) === null ? "—" : `${ccy}${fmtPrice(value, digits)}`;
}

function formatAlertLevels(rule: PriceAlert | undefined, style: "prompt" | "badge"): string {
  if (!rule) return "";
  const sep = style === "prompt" ? " / " : "，";
  const up = style === "prompt" ? `上方 ${rule.above}` : `≥ ${rule.above}`;
  const dn = style === "prompt" ? `下方 ${rule.below}` : `≤ ${rule.below}`;
  return [rule.above !== undefined ? up : "", rule.below !== undefined ? dn : ""].filter(Boolean).join(sep);
}

function formatQuoteMeta(item: WatchItem): { source?: string; timeLabel?: string } {
  const q = item.quote;
  const quotedAt = item.region === "fund" ? q?.nav_date : q?.as_of || q?.data_as_of;
  const timeLabel = quotedAt ? (item.region === "fund" ? `净值日 ${quotedAt}` : stamp(quotedAt)) : undefined;
  return { source: q?.source, timeLabel };
}

function toggleExpanded(symbol: string, restoreSelector?: string) {
  state.expanded = state.expanded === symbol ? null : symbol;
  renderRows(new Map());
  if (restoreSelector) document.querySelector<HTMLElement>(restoreSelector)?.focus();
}
const INDEX_NAMES: Record<string, string> = {
  sh000001: "上证指数", sz399001: "深证成指", sz399006: "创业板指", sh000688: "科创50", sh000300: "沪深300", sh000016: "上证50",
  "^HSI": "恒生指数", "^HSCE": "国企指数", "^HSTECH": "恒生科技",
  "^DJI": "道琼斯", "^IXIC": "纳斯达克", "^GSPC": "标普500", "^RUT": "罗素2000",
  "^N225": "日经225", "^TOPX": "东证指数", "^KS11": "KOSPI", "^KQ11": "KOSDAQ", "^TWII": "台湾加权",
};
const SORT_KEYS = new Set<SortKey>(["order", "price", "change_pct", "change", "turnover", "trend"]);
const EXACT_CODE_RE = /^(?:(?:sh|sz|bj)?\d{6}|\d{1,5}\.HK|\d{4}\.(?:T|TW|TWO)|\d{6}\.(?:KS|KQ)|TIAA\d{6})$/i;

const isRegion = (value: unknown): value is Region => typeof value === "string" && value in REGION_NAMES;
const isWatchRegion = (value: unknown): value is WatchRegion => value === "fund" || value === "advisor" || isRegion(value);
const isGroupFilter = (value: unknown): value is string => typeof value === "string" && value.startsWith("group:") && value.length > 6;

const state = {
  snap: null as Snapshot | null,
  region: "cn" as Region,
  sort: { key: "order" as SortKey, dir: -1 },
  filter: "all" as WatchRegion | "all" | string,
  groups: {} as Record<string, string>,
  alerts: {} as Record<string, PriceAlert>,
  selected: new Set<string>(),
  expanded: null as string | null,
  prices: new Map<string, number | null>(),
  marketCache: new Map<Region, Snapshot["market"]>(),
  sectionSigs: { ribbon: "", pulse: "", filters: "", rows: "", market: "" },
  pollTimer: undefined as ReturnType<typeof setTimeout> | undefined,
  undoTimer: undefined as ReturnType<typeof setTimeout> | undefined,
  toastTimer: undefined as ReturnType<typeof setTimeout> | undefined,
  searchTimer: undefined as ReturnType<typeof setTimeout> | undefined,
  searchSeq: 0,
  inflight: false,
  // A poll requested while one is in flight (e.g. right after a watchlist edit) runs once that one ends.
  dirty: false,
  saving: false,
  refreshing: false,
  error: null as string | null,
  lastOk: 0,
  fromCache: false,
  signature: "",
  // Set by the dsh shell when its plugin manager can open this bundle's page (with its Update button).
  pluginPage: false,
};

// ---------- storage ----------

function savePrefs() {
  writeJson(PREF_KEY, {
    region: state.region,
    sort: state.sort,
    filter: state.filter,
    groups: state.groups,
    alerts: state.alerts,
  });
}

function copyPrompt(prompt: string, successMessage: string) {
  if (typeof navigator !== "undefined" && typeof navigator.clipboard?.writeText === "function") {
    void navigator.clipboard.writeText(prompt).then(
      () => showToast(successMessage),
      () => showToast(`剪贴板不可用，请手动复制：${prompt}`),
    );
  } else {
    showToast(`剪贴板不可用，请手动复制：${prompt}`);
  }
}

function buildAnalyzePrompt(item: WatchItem | undefined, symbol: string, label: string, mode: PromptMode = "full"): string {
  const px = item ? watchPrice(item) : null;
  const pct = item?.quote?.change_pct;
  const ccy = item ? currencySymbol(item.region) : "";
  const digits = item ? priceDigits(symbol, item.region, px, false) : 2;
  const parts: string[] = [];
  if (px !== null) {
    parts.push(`当前参考价 ${fmtCurrencyPrice(px, ccy, digits)}${num(pct) !== null ? `（日涨跌 ${fmtPct(pct)}）` : ""}`);
  }
  const p30 = periodChange(item?.trend);
  if (p30 !== null) parts.push(`近30日 ${fmtPct(p30)}`);
  const levels = formatAlertLevels(state.alerts[symbol], "prompt");
  if (levels) parts.push(`关注价位：${levels}`);
  const ctx = parts.length ? `（${parts.join("；")}）` : "";
  if (mode === "anomaly") {
    return `请分析 ${label}（${symbol}）${ctx} 近期价格与量价异动的原因，结合新闻、公告与资金面给出判断。`;
  }
  if (mode === "action") {
    return `请评估 ${label}（${symbol}）${ctx} 当前的关键支撑位、压力位与观察条件，分别给出空仓观察与已持仓的应对思路。`;
  }
  return `请用 stock-analysis 全面分析 ${label}（${symbol}）${ctx}。`;
}

function detectRhythm(snap: Snapshot): { id: RhythmId; label: string; title: string } | null {
  const watchedRegions = new Set<Region>();
  for (const item of snap.watchlist) {
    watchedRegions.add(isRegion(item.region) ? item.region : "cn");
  }
  const regions = watchedRegions.size ? [...watchedRegions] : [state.region];
  const phases = regions.map(r => snap.phases?.[r]?.phase ?? "").filter(Boolean);
  if (!phases.length) return null;
  if (phases.some(p => INTRADAY_RHYTHM.has(p))) {
    return { id: "intraday", label: "盘中异动速览", title: "复制盘中自选股异动排查提示词" };
  }
  if (phases.some(p => p === "post_market")) {
    return { id: "post", label: "今日复盘", title: "复制盘后自选股与大盘复盘提示词" };
  }
  if (phases.some(p => p === "pre_market")) {
    return { id: "pre", label: "盘前要点", title: "复制盘前自选股与事件催化提示词" };
  }
  if (phases.length === regions.length && phases.every(p => p === "closed")) {
    return { id: "closed", label: "休市深研", title: "复制休市期间自选股深度体检提示词" };
  }
  return null;
}

function renderRhythm() {
  const btn = $("rhythm-action");
  const snap = state.snap;
  const rhythm = snap && snap.watchlist.length ? detectRhythm(snap) : null;
  if (!rhythm) {
    btn.hidden = true;
    return;
  }
  btn.textContent = rhythm.label;
  btn.title = rhythm.title;
  btn.dataset.rhythm = rhythm.id;
  btn.hidden = false;
}

// ---------- rendering ----------

const isTrading = (phase: Phase | null | undefined) => TRADING.has(phase?.phase ?? "");

function renderStatus() {
  const node = $("status");
  node.replaceChildren();
  const snap = state.snap;
  if (state.error) {
    node.append(el("span", "warn", snap ? `更新失败，显示的是 ${clock(state.lastOk || snap.fetchedAt)} 的数据 · ${state.error}` : state.error));
    return;
  }
  if (!snap) {
    node.textContent = "正在连接行情服务…";
    return;
  }
  const open = REGIONS.filter(region => isTrading(snap.phases?.[region]));
  if (open.length) {
    node.append(el("span", "live"), document.createTextNode(`${open.map(region => REGION_NAMES[region]).join("、")}交易中 · `));
  }
  node.append(document.createTextNode(state.fromCache ? "显示上次数据，正在更新…" : `${clock(state.lastOk, true)} 已同步`));
  renderRhythm();
  if (!state.fromCache && [...(snap.ribbon || []), ...snap.market.indices].some(isStale)) {
    node.append(document.createTextNode(" · "), el("span", "warn", "部分指数更新失败"));
  }
  if (!state.fromCache && snap.pending > 0) node.append(document.createTextNode(` · 后台更新 ${snap.pending} 项`));
  $("refresh").classList.toggle("busy", !state.fromCache && snap.pending > 0);
}

function isStale(row: IndexRow): boolean {
  return Boolean(row.error && row.quote);
}

function renderVersion() {
  const plugin = state.snap?.plugin;
  $("version").textContent = plugin ? `${plugin.name} v${plugin.version}` : "";
  const update = $("update");
  update.hidden = !plugin?.latest;
  if (!plugin?.latest) return;
  $("update-version").textContent = `↑ v${plugin.latest}`;
  const tip = `新版本 v${plugin.latest} 已发布（当前 v${plugin.version}），${state.pluginPage ? "点击前往插件页更新" : "点击查看发布说明"}`;
  update.title = tip;
  update.setAttribute("aria-label", tip);
}

function staleTitle(row: IndexRow): string {
  return `更新失败，显示上次报价${row.updatedAt ? `（${clock(row.updatedAt)}）` : ""}`;
}

function groupByRegion(list: IndexRow[]): Map<Region, IndexRow[]> {
  const groups = new Map<Region, IndexRow[]>();
  for (const item of list) {
    const group = groups.get(item.region) ?? [];
    group.push(item);
    groups.set(item.region, group);
  }
  return groups;
}

function renderRibbon() {
  const snap = state.snap;
  const sig = snap ? JSON.stringify({ ribbon: snap.ribbon, phases: snap.phases }) : "__loading__";
  if (sig === state.sectionSigs.ribbon) return;
  state.sectionSigs.ribbon = sig;
  const track = $("ribbon");
  track.replaceChildren();
  if (!snap) {
    for (let i = 0; i < 6; i++) {
      const tile = el("div", "tile");
      tile.append(skeleton(56), skeleton(60));
      track.append(tile);
    }
    return;
  }
  for (const [region, rows] of groupByRegion(snap.ribbon || [])) {
    const group = el("div", "rgroup");
    const phase = snap.phases?.[region];
    const head = el("div", "rgroup-head");
    head.append(el("span", `dot${isTrading(phase) ? " on" : ""}`), el("span", "", REGION_NAMES[region]), el("span", "phase", phase?.phase_label || ""));
    const tiles = el("div", "rgroup-tiles");
    for (const row of rows) {
      const tile = el("button", "tile");
      tile.type = "button";
      tile.dataset.region = region;
      tile.title = `查看${REGION_NAMES[region]}市场`;
      tile.append(el("span", "tile-name", INDEX_NAMES[row.code] || row.quote?.name || row.code));
      if (row.quote && num(row.quote.price) !== null) {
        tile.append(
          el("span", `tile-price ${dir(row.quote.change_pct)}`, fmtPrice(row.quote.price, 2)),
          el("span", `tile-pct ${dir(row.quote.change_pct)}`, fmtPct(row.quote.change_pct)),
        );
        if (isStale(row)) {
          tile.classList.add("is-stale");
          tile.title = staleTitle(row);
        }
      } else if (row.loading) {
        tile.append(skeleton(64), skeleton(40));
      } else {
        tile.append(el("span", "tile-price flat", "—"));
        tile.title = row.error || "该指数暂时没有报价";
      }
      const chart = sparkCached(`ribbon:${row.code}`, row.trend, 114, 22);
      if (chart) tile.append(chart);
      tiles.append(tile);
    }
    group.append(head, tiles);
    track.append(group);
  }
  updateRibbonNav();
}

function updateRibbonNav() {
  const track = $("ribbon");
  const wrap = $("ribbon-wrap");
  const left = track.scrollLeft > 4;
  const right = track.scrollLeft + track.clientWidth < track.scrollWidth - 4;
  wrap.classList.toggle("more-left", left);
  wrap.classList.toggle("more-right", right);
  wrap.querySelector<HTMLButtonElement>(".prev")!.hidden = !left;
  wrap.querySelector<HTMLButtonElement>(".next")!.hidden = !right;
}

function breadthBar(up: number, flat: number, down: number): HTMLSpanElement {
  const total = up + flat + down || 1;
  const bar = el("span", "breadth-bar");
  bar.setAttribute("role", "img");
  bar.setAttribute("aria-label", `上涨 ${up} 家，平盘 ${flat} 家，下跌 ${down} 家`);
  for (const [cls, count] of [["u", up], ["f", flat], ["d", down]] as const) {
    const part = el("span", cls);
    part.style.width = `${count / total * 100}%`;
    bar.append(part);
  }
  return bar;
}

function statsCounts(stats: Stats): [number, number, number] {
  return [num(stats.up_count) ?? 0, num(stats.flat_count) ?? 0, num(stats.down_count) ?? 0];
}

const BREADTH_REGIONS = ["cn", "hk", "us"] as const;

function renderPulse() {
  const sig = JSON.stringify(BREADTH_REGIONS.map(region => state.snap?.stats?.[region] ?? null));
  if (sig === state.sectionSigs.pulse) return;
  state.sectionSigs.pulse = sig;
  const node = $("pulse");
  node.replaceChildren();
  for (const region of BREADTH_REGIONS) {
    const slot = state.snap?.stats?.[region];
    const stats = slot?.value;
    const group = el("span", "breadth");
    group.append(el("span", "label", REGION_NAMES[region]));
    if (!stats) {
      group.append(el("span", "", slot?.error && !slot.loading ? "暂不可用" : "统计中…"));
    } else {
      const [up, flat, down] = statsCounts(stats);
      const upText = el("span", "up", "涨 ");
      upText.append(el("strong", "up", up));
      const downText = el("span", "down", "跌 ");
      downText.append(el("strong", "down", down));
      group.append(upText, breadthBar(up, flat, down), downText);
    }
    node.append(group);
  }
}

function alertHit(symbol: string, price: number | null): string | null {
  if (price === null) return null;
  const rule = state.alerts[symbol];
  if (!rule) return null;
  if (typeof rule.above === "number" && Number.isFinite(rule.above) && price >= rule.above) return `触达 ≥ ${rule.above}`;
  if (typeof rule.below === "number" && Number.isFinite(rule.below) && price <= rule.below) return `触达 ≤ ${rule.below}`;
  return null;
}

function renderFilters() {
  const node = $("filters");
  const items = state.snap?.watchlist || [];
  const counts = new Map<WatchRegion, number>();
  const groupCounts = new Map<string, number>();
  for (const item of items) {
    counts.set(item.region, (counts.get(item.region) || 0) + 1);
    const grp = state.groups[item.symbol];
    if (grp) groupCounts.set(grp, (groupCounts.get(grp) || 0) + 1);
  }
  if (counts.size < 2 && groupCounts.size === 0) {
    node.hidden = true;
    state.filter = "all";
    state.sectionSigs.filters = "hidden";
    return;
  }
  if (state.filter !== "all") {
    if (isGroupFilter(state.filter)) {
      if (!groupCounts.has(state.filter.slice(6))) state.filter = "all";
    } else if (!isWatchRegion(state.filter) || !counts.has(state.filter)) {
      state.filter = "all";
    }
  }
  const sig = `${state.filter}:${items.length}:${[...counts.entries()].map(([k, v]) => `${k}=${v}`).join(",")}:${[...groupCounts.entries()].map(([k, v]) => `${k}=${v}`).join(",")}`;
  if (sig === state.sectionSigs.filters) return;
  state.sectionSigs.filters = sig;
  node.hidden = false;
  node.replaceChildren();
  const chips: Array<[string, string, number]> = [
    ["all", "全部", items.length],
  ];
  for (const [region, label] of Object.entries(WATCH_REGION_NAMES)) {
    if (isWatchRegion(region) && counts.has(region)) chips.push([region, label, counts.get(region)!]);
  }
  for (const [grp, count] of groupCounts.entries()) {
    chips.push([`group:${grp}`, `#${grp}`, count]);
  }
  for (const [key, label, count] of chips) {
    const chip = el("button", "chip", `${label} ${count}`);
    chip.type = "button";
    chip.dataset.filter = key;
    chip.setAttribute("aria-pressed", String(state.filter === key));
    node.append(chip);
  }
}

function watchPrice(item: WatchItem): number | null {
  return num(item.region === "fund" ? item.quote?.nav : item.quote?.price);
}

function sortValue(item: WatchItem, key: Exclude<SortKey, "order">): number | null {
  if (key === "price") return watchPrice(item);
  if (key === "trend") return periodChange(item.trend);
  return num(item.quote?.[key]);
}

function visibleItems(): WatchItem[] {
  const items = (state.snap?.watchlist || []).filter(item => {
    if (state.filter === "all") return true;
    if (isGroupFilter(state.filter)) return state.groups[item.symbol] === state.filter.slice(6);
    return item.region === state.filter;
  });
  const { key, dir: direction } = state.sort;
  if (key === "order") return items;
  return items
    .map((item, index) => ({ item, index, value: sortValue(item, key) }))
    .sort((a, b) => {
      if (a.value === null && b.value === null) return a.index - b.index;
      if (a.value === null) return 1;
      if (b.value === null) return -1;
      return (b.value - a.value) * direction || a.index - b.index;
    })
    .map(entry => entry.item);
}

function rangeCell(quote: Quote | null, digits: number): HTMLElement {
  const low = num(quote?.low);
  const high = num(quote?.high);
  const price = num(quote?.price);
  if (!quote || low === null || high === null || price === null || high <= low) return el("span", "amount", "—");
  const wrap = el("div", `range ${dir(quote.change_pct)}`);
  const track = el("div", "range-track");
  const pct = (value: number) => Math.min(100, Math.max(0, (value - low) / (high - low) * 100));
  const pricePct = pct(price);
  const prev = num(quote.prev_close);
  const hasPrev = prev !== null && prev >= low && prev <= high;
  const fill = el("span", "range-fill");
  const anchorPct = hasPrev ? pct(prev) : 0;
  fill.style.left = `${Math.min(anchorPct, pricePct)}%`;
  fill.style.width = `${Math.abs(pricePct - anchorPct)}%`;
  track.append(fill);
  if (hasPrev) {
    const tick = el("span", "range-prev");
    tick.style.left = `${anchorPct}%`;
    track.append(tick);
  }
  const mark = el("span", "range-mark");
  mark.style.left = `${pricePct}%`;
  track.append(mark);
  const amplitude = prev ? `振幅 ${fixed((high - low) / prev * 100, 2)}%` : `${fixed(low, digits)}–${fixed(high, digits)}`;
  wrap.append(track, el("div", "range-label", amplitude));
  wrap.title = `最低 ${fixed(low, digits)} · 最高 ${fixed(high, digits)}${prev !== null ? ` · 昨收 ${fixed(prev, digits)}` : ""}`;
  return wrap;
}

function emptyRow(): HTMLTableRowElement {
  const row = el("tr");
  const cell = el("td", "empty");
  cell.colSpan = 8;
  cell.append(el("strong", "", "还没有自选股"), el("p", "", "添加 600519、00700.HK 或 AAPL 这样的代码，或直接选一组常用标的快速体验。"));
  const button = el("button", "btn primary", "添加自选");
  button.type = "button";
  button.dataset.action = "open-add";
  cell.append(button);
  const presets = el("div", "empty-presets");
  for (const preset of EMPTY_PRESETS) {
    const btn = el("button", "detail-btn", preset.label);
    btn.type = "button";
    btn.dataset.preset = preset.id;
    presets.append(btn);
  }
  cell.append(presets);
  row.append(cell);
  return row;
}

function renderCompareBar() {
  const bar = $("watch-compare");
  const snap = state.snap;
  const active = typeof document !== "undefined" ? (document.activeElement as HTMLElement | null) : null;
  const restoreCompare = active?.dataset?.compareCopy ? "button[data-compare-copy]"
    : active?.dataset?.compareClear ? "button[data-compare-clear]" : null;
  if (!snap || state.selected.size < 2) {
    bar.hidden = true;
    bar.replaceChildren();
    return;
  }
  const picked = snap.watchlist.filter(item => state.selected.has(item.symbol));
  if (picked.length < 2) {
    bar.hidden = true;
    bar.replaceChildren();
    return;
  }
  const names = picked.map(item => item.quote?.name || item.symbol).join(" / ");
  const copyBtn = el("button", "detail-btn primary", `对比这 ${picked.length} 只`);
  copyBtn.type = "button";
  copyBtn.dataset.compareCopy = "1";
  const clearBtn = el("button", "detail-btn", "清空");
  clearBtn.type = "button";
  clearBtn.dataset.compareClear = "1";
  bar.replaceChildren(
    el("span", "focus-label", "横向对比"),
    el("span", "compare-names", names),
    copyBtn,
    clearBtn,
  );
  bar.hidden = false;
  if (restoreCompare) bar.querySelector<HTMLElement>(restoreCompare)?.focus();
}

function amplitudePct(quote: Quote | null): number | null {
  const high = num(quote?.high);
  const low = num(quote?.low);
  const prev = num(quote?.prev_close);
  if (high === null || low === null || prev === null || prev <= 0 || high < low) return null;
  return ((high - low) / prev) * 100;
}

function renderFocus(items: WatchItem[], alertsEnabled: boolean) {
  const bar = $("watch-focus");
  if (!alertsEnabled) {
    bar.hidden = true;
    bar.replaceChildren();
    return;
  }
  const candidates: Array<{ item: WatchItem; score: number; reason: string; tone: Direction | "alert"; isAlert: boolean }> = [];
  for (const item of items) {
    const quote = item.quote;
    if (!quote || item.quoteError || quote.stale) continue;
    const price = watchPrice(item);
    const hit = alertHit(item.symbol, price);
    if (hit) {
      candidates.push({ item, score: 1000, reason: hit, tone: "alert", isAlert: true });
      continue;
    }
    const pct = num(quote.change_pct);
    const amp = amplitudePct(quote);
    if (pct !== null && Math.abs(pct) >= 3) {
      candidates.push({ item, score: Math.abs(pct), reason: fmtPct(pct), tone: dir(pct), isAlert: false });
    } else if (amp !== null && amp >= 5) {
      candidates.push({ item, score: amp * 0.5, reason: `振幅 ${fixed(amp, 1)}%`, tone: dir(pct), isAlert: false });
    }
  }
  candidates.sort((a, b) => b.score - a.score);
  const top = candidates.slice(0, 3);
  if (!top.length) {
    bar.hidden = true;
    bar.replaceChildren();
    return;
  }
  bar.replaceChildren(el("span", "focus-label", "今日焦点"));
  for (const entry of top) {
    const pill = el("button", `focus-pill${entry.isAlert ? " is-alert" : ""}`);
    pill.type = "button";
    pill.dataset.focus = entry.item.symbol;
    pill.append(
      el("span", "", entry.item.quote?.name || entry.item.symbol),
      el("span", `focus-reason ${entry.tone === "alert" ? "" : entry.tone}`, entry.reason),
    );
    bar.append(pill);
  }
  bar.hidden = false;
}

function renderDetailRow(item: WatchItem, digits: number, hitAlert: string | null, colSpan: number): HTMLTableRowElement {
  const tr = el("tr", "detail-row");
  tr.dataset.detail = item.symbol;
  const td = el("td");
  td.colSpan = colSpan;
  const panelNode = el("div", "detail-panel");

  const left = el("div");
  const metrics = el("div", "detail-metrics");
  const q = item.quote;
  const ccy = currencySymbol(item.region);
  const addMetric = (label: string, val: string) => {
    const wrap = el("span");
    wrap.append(document.createTextNode(label), el("strong", "", val));
    metrics.append(wrap);
  };
  if (item.region === "fund") {
    addMetric("单位净值", fmtCurrencyPrice(q?.nav ?? q?.price, ccy, digits));
    addMetric("净值日期", q?.nav_date || "—");
  } else if (item.region !== "advisor") {
    if (num(q?.open) !== null) addMetric("今开", fmtCurrencyPrice(q?.open, ccy, digits));
    addMetric("最高", fmtCurrencyPrice(q?.high, ccy, digits));
    addMetric("最低", fmtCurrencyPrice(q?.low, ccy, digits));
    addMetric("昨收", fmtCurrencyPrice(q?.prev_close, ccy, digits));
  }
  const p30 = periodChange(item.trend);
  if (p30 !== null) addMetric("30日", fmtPct(p30));
  left.append(metrics);

  const subParts: string[] = [];
  const levels = formatAlertLevels(state.alerts[item.symbol], "badge");
  if (levels) subParts.push(`提醒：${levels}${hitAlert ? `（${hitAlert}）` : ""}`);
  const qMeta = formatQuoteMeta(item);
  if (qMeta.source || qMeta.timeLabel) {
    subParts.push([qMeta.source && `来源 ${qMeta.source}`, qMeta.timeLabel].filter(Boolean).join(" · "));
  }
  if (subParts.length) left.append(el("div", "detail-sub", subParts.join(" ｜ ")));

  const actions = el("div", "detail-actions");
  const label = q?.name || item.symbol;
  const makeBtn = (text: string, dataKey: string, dataVal: string, primary = false, mode?: PromptMode) => {
    const btn = el("button", `detail-btn${primary ? " primary" : ""}`, text);
    btn.type = "button";
    btn.dataset[dataKey] = dataVal;
    btn.dataset.label = label;
    if (mode) btn.dataset.mode = mode;
    return btn;
  };
  const rule = state.alerts[item.symbol];
  actions.append(
    makeBtn("全面体检", "analyze", item.symbol, true, "full"),
    makeBtn("异动归因", "analyze", item.symbol, false, "anomaly"),
    makeBtn("关键位评估", "analyze", item.symbol, false, "action"),
    makeBtn(rule?.above || rule?.below ? "改价格提醒" : "设价格提醒", "alert", item.symbol),
  );

  panelNode.append(left, actions);
  td.append(panelNode);
  tr.append(td);
  return tr;
}

function renderRows(flash: Map<string, Direction>) {
  if (state.snap) {
    const valid = new Set(state.snap.watchlist.map(item => item.symbol));
    for (const sym of state.selected) {
      if (!valid.has(sym)) state.selected.delete(sym);
    }
  }
  const items = state.snap ? visibleItems() : null;
  const alertsEnabled = !state.fromCache && !state.error;
  const sig = items === null ? "__loading__" : JSON.stringify({
    empty: !state.snap?.watchlist.length,
    sort: state.sort,
    filter: state.filter,
    groups: state.groups,
    alerts: state.alerts,
    selected: [...state.selected],
    expanded: state.expanded,
    alertsEnabled,
    items,
  });
  if (flash.size === 0 && sig === state.sectionSigs.rows) return;
  state.sectionSigs.rows = sig;
  const body = $("rows");
  body.replaceChildren();
  if (!state.snap) {
    $("watch-focus").hidden = true;
    $("watch-compare").hidden = true;
    document.querySelector(".quotes")?.classList.remove("hide-amount");
    for (let i = 0; i < 3; i++) {
      const row = el("tr");
      for (const width of [120, 56, 70, 48, 90, 56, 120, 0]) {
        const cell = el("td");
        if (width) cell.append(skeleton(width));
        row.append(cell);
      }
      body.append(row);
    }
    return;
  }
  if (!state.snap.watchlist.length) {
    $("watch-focus").hidden = true;
    $("watch-compare").hidden = true;
    document.querySelector(".quotes")?.classList.remove("hide-amount");
    pruneSparkCache("watch:");
    body.append(emptyRow());
    return;
  }
  renderFocus(items!, alertsEnabled);
  renderCompareBar();
  const hasAnyTurnover = items!.some(item => (!item.quote && item.quoteLoading) || (num(item.quote?.turnover) ?? 0) > 0);
  document.querySelector(".quotes")?.classList.toggle("hide-amount", !hasAnyTurnover);
  const detailColSpan = hasAnyTurnover ? 8 : 7;
  const activeWatchKeys = new Set(state.snap.watchlist.map(item => `watch:${item.symbol}`));
  pruneSparkCache("watch:", activeWatchKeys);
  for (const item of items!) {
    const quote = item.quote;
    const price = watchPrice(item);
    const digits = priceDigits(item.symbol, item.region, price, false);
    const change = dir(quote?.change_pct);
    const isExpanded = state.expanded === item.symbol;
    const row = el("tr", `watch-row${isExpanded ? " is-expanded" : ""}`);
    row.dataset.symbol = item.symbol;
    const hitAlert = alertsEnabled && !item.quoteError && !quote?.stale ? alertHit(item.symbol, price) : null;
    if (hitAlert) row.classList.add("is-alert");

    const nameCell = el("td", "c-name");
    const fullName = quote?.name || item.symbol;
    nameCell.append(el("span", "name", fullName));
    const meta = el("div", "meta");
    meta.append(el("span", "code", item.symbol), el("span", "tag", WATCH_REGION_NAMES[item.region]));
    const grp = state.groups[item.symbol];
    if (grp) meta.append(el("span", "tag group-tag", `#${grp}`));
    if (hitAlert) meta.append(el("span", "tag alert-badge", hitAlert));
    if (item.region === "fund" && quote?.nav_date) meta.append(el("span", "", `净值日 ${quote.nav_date}`));
    if (item.region === "advisor" && quote?.advisor_org) meta.append(el("span", "", quote.advisor_org));
    if (item.region !== "fund" && quote?.stale) meta.append(el("span", "stale", "报价可能不是最新"));
    if (item.quoteError) meta.append(el("span", "stale", quote ? "更新失败，显示上次数据" : item.quoteError));
    nameCell.append(meta);
    const qMeta = formatQuoteMeta(item);
    const asOf = qMeta.timeLabel && (item.region === "fund" ? qMeta.timeLabel : `数据时间 ${qMeta.timeLabel}`);
    const evidence = [fullName !== item.symbol ? fullName : "", qMeta.source && `来源 ${qMeta.source}`, asOf].filter(Boolean).join(" · ");
    if (evidence) nameCell.title = evidence;

    const loadingQuote = !quote && item.quoteLoading;
    const cell = (className: string, content: Node) => {
      const td = el("td", className);
      td.append(content);
      return td;
    };
    const ccy = currencySymbol(item.region);
    let priceNode: HTMLElement;
    if (item.region === "advisor") {
      priceNode = el("span", "amount", "无统一净值");
    } else if (loadingQuote) {
      priceNode = skeleton(56);
    } else {
      priceNode = el("span", `price ${change}`);
      if (price !== null && ccy) priceNode.append(el("span", "ccy", ccy));
      priceNode.append(el("span", "price-val", fmtPrice(price, digits)));
    }
    const flashed = flash.get(item.symbol);
    if (!loadingQuote && flashed) priceNode.classList.add(`flash-${flashed}`);
    const trendCell = el("div", "trend-cell");
    const chart = sparkCached(`watch:${item.symbol}`, item.trend, 108, 30, digits, item.region === "fund");
    if (chart) {
      const period = periodChange(item.trend);
      trendCell.append(chart, el("span", `trend-pct ${dir(period)}`, fmtPct(period)));
    } else if (item.trendError || item.region === "advisor" || (item.region === "fund" && !loadingQuote)) {
      trendCell.append(el("span", "amount", "暂无走势"));
      if (item.trendError) trendCell.title = item.trendError;
    } else {
      trendCell.append(skeleton(108));
    }
    const actions = el("div", "row-actions");
    const analyze = el("button", "row-btn");
    analyze.type = "button";
    analyze.dataset.analyze = item.symbol;
    analyze.dataset.label = fullName;
    analyze.title = "复制带上下文的分析提示词";
    analyze.setAttribute("aria-label", `复制 ${fullName} 分析提示词`);
    analyze.append(icon(["M4 15l4-4 3 3 5-7", "M13 7h3v3"], 13));

    const isSelected = state.selected.has(item.symbol);
    const selectBtn = el("button", `row-btn${isSelected ? " is-selected" : ""}`);
    selectBtn.type = "button";
    selectBtn.dataset.select = item.symbol;
    selectBtn.setAttribute("aria-pressed", String(isSelected));
    selectBtn.setAttribute("aria-label", `${isSelected ? "取消选择" : "选择"} ${fullName} 用于横向对比`);
    selectBtn.title = isSelected ? "已选中（点击取消对比）" : "勾选用于多股横向对比";
    selectBtn.append(icon(isSelected ? ["M4.5 10.5l3.5 3.5 7.5-8"] : ["M4.5 4.5h11v11h-11z"], 13));

    const expandBtn = el("button", `row-btn${isExpanded ? " is-set" : ""}`);
    expandBtn.type = "button";
    expandBtn.dataset.expand = item.symbol;
    expandBtn.setAttribute("aria-expanded", String(isExpanded));
    expandBtn.setAttribute("aria-label", `${isExpanded ? "收起" : "展开"} ${fullName} 详情`);
    expandBtn.title = isExpanded ? "收起详情" : "展开详情与快捷提问";
    expandBtn.append(icon([isExpanded ? "M6 12l4-4 4 4" : "M6 8l4 4 4-4"], 13));

    const hasAlert = Boolean(state.alerts[item.symbol]?.above || state.alerts[item.symbol]?.below);
    const alertBtn = el("button", `row-btn${hasAlert ? " is-set" : ""}`);
    alertBtn.type = "button";
    alertBtn.dataset.alert = item.symbol;
    alertBtn.dataset.label = fullName;
    alertBtn.title = hasAlert ? "修改或清除价格提醒" : "设置价格阈值提醒";
    alertBtn.setAttribute("aria-label", `设置 ${fullName} 价格提醒`);
    alertBtn.append(icon(["M10 3a4.5 4.5 0 0 1 4.5 4.5V12l1.5 2H4l1.5-2V7.5A4.5 4.5 0 0 1 10 3z", "M8.5 16a1.5 1.5 0 0 0 3 0"], 13));

    const groupBtn = el("button", `row-btn${grp ? " is-set" : ""}`);
    groupBtn.type = "button";
    groupBtn.dataset.group = item.symbol;
    groupBtn.dataset.label = fullName;
    groupBtn.title = grp ? `分组：#${grp}（点击修改）` : "设置自选分组标签";
    groupBtn.setAttribute("aria-label", `设置 ${fullName} 分组`);
    groupBtn.append(icon(["M4 6h12", "M4 10h8", "M4 14h6"], 13));

    const remove = el("button", "remove");
    remove.type = "button";
    remove.dataset.remove = item.symbol;
    remove.dataset.label = fullName;
    remove.setAttribute("aria-label", `从自选中删除 ${fullName}`);
    remove.title = "删除";
    remove.append(icon(["M5.5 5.5l9 9", "M14.5 5.5l-9 9"]));
    actions.append(selectBtn, expandBtn, analyze, alertBtn, groupBtn, remove);

    row.append(
      nameCell,
      cell("c-num", priceNode),
      cell("c-num", loadingQuote ? skeleton(70) : el("span", `pill ${change}`, fmtPct(quote?.change_pct))),
      cell("c-num c-change", loadingQuote ? skeleton(44) : el("span", `change ${change}`, fmtSigned(quote?.change, digits))),
      cell("c-range", loadingQuote ? skeleton(96) : rangeCell(quote, digits)),
      cell("c-num c-amount", loadingQuote ? skeleton(52) : el("span", "amount", fmtAmount(quote?.turnover))),
      cell("c-trend", trendCell),
      cell("c-act", actions),
    );
    body.append(row);
    if (isExpanded) {
      body.append(renderDetailRow(item, digits, hitAlert, detailColSpan));
    }
  }
  for (const th of document.querySelectorAll<HTMLTableCellElement>(".quotes th")) {
    const key = th.querySelector<HTMLButtonElement>("button")?.dataset.sort;
    if (key && key !== "order" && key === state.sort.key) th.setAttribute("aria-sort", state.sort.dir > 0 ? "descending" : "ascending");
    else th.removeAttribute("aria-sort");
  }
}

function renderTabs() {
  const node = $("market-tabs");
  node.replaceChildren();
  for (const region of REGIONS) {
    const tab = el("button", "tab");
    tab.type = "button";
    tab.setAttribute("role", "tab");
    tab.dataset.region = region;
    const selected = region === state.region;
    tab.setAttribute("aria-selected", String(selected));
    tab.tabIndex = selected ? 0 : -1;
    const phase = state.snap?.phases?.[region];
    if (isTrading(phase)) tab.append(el("span", "dot on"));
    tab.append(document.createTextNode(REGION_NAMES[region]));
    if (phase?.phase_label) tab.title = phase.phase_label;
    node.append(tab);
  }
}

function panel(title: string, note: string): HTMLDivElement {
  const node = el("div", "panel");
  const head = el("div", "panel-head");
  head.append(el("h3", "", title));
  if (note) head.append(el("span", "", note));
  node.append(head);
  return node;
}

function phaseNote(phase: Phase | null | undefined): string {
  if (!phase) return "";
  return [phase.phase_label, phase.local_time && `当地 ${phase.local_time.slice(11, 16)}`].filter(Boolean).join(" · ");
}

function indexPanel(market: Snapshot["market"], phase: Phase | null | undefined): HTMLDivElement {
  const node = panel("指数", phaseNote(phase));
  const table = el("table", "idx");
  const body = el("tbody");
  for (const row of market.indices) {
    const tr = el("tr");
    const name = el("td");
    name.append(el("span", "iname", INDEX_NAMES[row.code] || row.quote?.name || row.code), el("span", "icode", row.code));
    const price = el("td", `iprice ${dir(row.quote?.change_pct)}`);
    const pct = el("td", `ipct ${dir(row.quote?.change_pct)}`);
    if (row.quote && num(row.quote.price) !== null) {
      price.textContent = fmtPrice(row.quote.price, 2);
      pct.textContent = `${fmtSigned(row.quote.change, 2)}  ${fmtPct(row.quote.change_pct)}`;
      if (isStale(row)) {
        tr.classList.add("is-stale");
        tr.title = staleTitle(row);
      }
    } else if (row.loading) {
      price.append(skeleton(64));
      pct.append(skeleton(80));
    } else {
      price.textContent = "—";
      pct.textContent = row.error || "暂不可用";
      pct.className = "ipct flat";
    }
    const chartCell = el("td", "ispark");
    const chart = sparkCached(`idx:${row.code}`, row.trend, 110, 26);
    if (chart) chartCell.append(chart);
    tr.append(name, price, pct, chartCell);
    body.append(tr);
  }
  table.append(body);
  node.append(table);
  return node;
}

function statsPanel(region: Region, slot: Slot<Stats> | undefined): HTMLDivElement {
  const stats = slot?.value;
  const aShare = region === "cn";
  const tradeDate = aShare && stats ? (stats.trade_date ? `交易日 ${stats.trade_date}` : "日期未知") : "";
  const updated = slot?.updatedAt ? `更新于 ${clock(slot.updatedAt)}` : "";
  const node = panel("涨跌分布", [tradeDate, updated].filter(Boolean).join(" · "));
  if (!stats) {
    node.append(el("p", "panel-note", slot?.error && !slot.loading ? slot.error : "正在统计全市场涨跌…"));
    return node;
  }
  const [up, flat, down] = statsCounts(stats);
  const wide = el("div", "breadth-wide");
  const legend = el("div", "breadth-legend");
  legend.append(el("span", "up", `上涨 ${up}`), el("span", "flat", `平盘 ${flat}`), el("span", "down", `下跌 ${down}`));
  wide.append(breadthBar(up, flat, down), legend);
  const list = el("dl", "stats");
  // HK/US have no price limits and no turnover total; their rows are dropped rather than shown as blanks.
  const rows: Array<[string, string | number, string]> = [
    ...(aShare ? [["涨停", num(stats.limit_up_count) ?? "—", "up"], ["跌停", num(stats.limit_down_count) ?? "—", "down"]] as Array<[string, string | number, string]> : []),
    ["涨幅中位数", fmtPct(stats.median_change_pct), dir(stats.median_change_pct)],
    ...(aShare ? [["总成交额", fmtAmount(stats.total_turnover), ""]] as Array<[string, string | number, string]> : []),
    ["统计股票", num(stats.total_stocks) ?? up + flat + down, ""],
  ];
  for (const [label, value, cls] of rows) {
    const item = el("div");
    item.append(el("dt", "", label), el("dd", cls, value));
    list.append(item);
  }
  node.append(wide, list);
  return node;
}

function sectorsPanel(slot: Snapshot["sectors"] | undefined): HTMLDivElement {
  const value = slot?.value;
  const node = panel("行业", slot?.updatedAt ? `更新于 ${clock(slot.updatedAt)}` : "");
  if (!value) {
    node.append(el("p", "panel-note", slot?.error && !slot.loading ? slot.error : "正在读取行业排行…"));
    return node;
  }
  const grid = el("div", "sectors");
  const scale = Math.max(...[...value.top, ...value.bottom].map(row => Math.abs(num(row.change_pct) ?? 0)), 1);
  for (const [title, rows] of [["领涨", value.top], ["领跌", value.bottom]] as const) {
    const column = el("div");
    column.append(el("h4", "", title));
    for (const row of rows) {
      const item = el("div", `sector ${dir(row.change_pct)}`);
      const bar = el("div", "sector-bar");
      const fill = el("span");
      fill.style.width = `${Math.abs(num(row.change_pct) ?? 0) / scale * 100}%`;
      bar.append(fill);
      item.append(el("span", "sector-name", row.name), el("span", "sector-pct", fmtPct(row.change_pct)), bar);
      if (row.leading_stock) item.append(el("span", "sector-lead", `${row.leading_stock} ${fmtPct(row.leading_change_pct)}`));
      column.append(item);
    }
    grid.append(column);
  }
  node.append(grid);
  return node;
}

function sessionPanel(region: Region, phase: Phase | null | undefined): HTMLDivElement {
  const node = panel("交易时段", "");
  const body = el("div", "session");
  const list = el("dl");
  const sessions = Array.isArray(phase?.sessions)
    ? phase.sessions.map(item => (Array.isArray(item) ? item.join("–") : "")).filter(Boolean).join(" / ")
    : "";
  const facts: Array<[string, string | undefined]> = [
    ["状态", phase?.phase_label],
    ["当地时间", phase?.local_time?.replace("T", " ").slice(0, 16)],
    ["时区", phase?.timezone],
    ["时段", sessions],
  ];
  for (const [label, value] of facts) {
    if (!value) continue;
    list.append(el("dt", "", label), el("dd", "", value));
  }
  const missing = (BREADTH_REGIONS as readonly Region[]).includes(region) ? "行业排行" : "全市场涨跌分布与行业排行";
  body.append(list, el("p", "", `${missing}目前只有 A 股数据，${REGION_NAMES[region]}暂不提供，不用指数涨跌代替。`));
  node.append(body);
  return node;
}

function renderMarket() {
  const snap = state.snap;
  const market = snap?.market?.region === state.region ? snap.market : state.marketCache.get(state.region);
  const phase = snap?.phases?.[state.region];
  const stats = snap?.stats?.[state.region];
  const sectors = state.region === "cn" ? snap?.sectors : null;
  const sig = JSON.stringify({ region: state.region, phases: snap?.phases ?? null, market: market ?? null, stats: stats ?? null, sectors: sectors ?? null });
  if (sig === state.sectionSigs.market) return;
  state.sectionSigs.market = sig;
  renderTabs();
  const body = $("market-body");
  body.replaceChildren();
  if (!snap || !market) {
    const loading = panel("指数", "加载中…");
    loading.append(el("p", "panel-note", "正在读取该市场的指数…"));
    body.append(loading);
    return;
  }
  body.append(indexPanel(market, phase));
  const side = el("div", "side");
  if (state.region === "cn") side.append(statsPanel("cn", stats), sectorsPanel(snap.sectors));
  else if ((BREADTH_REGIONS as readonly Region[]).includes(state.region)) side.append(statsPanel(state.region, stats), sessionPanel(state.region, phase));
  else side.append(sessionPanel(state.region, phase));
  body.append(side);
}

function render(flash = new Map<string, Direction>()) {
  $("watch-count").textContent = state.snap ? `${state.snap.watchlist.length} / 30` : "";
  renderStatus();
  renderVersion();
  renderRibbon();
  renderPulse();
  renderFilters();
  renderRows(flash);
  renderMarket();
  // Only hide tooltip if the chart being hovered was detached by a section rebuild.
  clearDetachedSparkTip();
}

function applySnapshot(snap: Snapshot, fromCache = false) {
  if (snap.market?.region) state.marketCache.set(snap.market.region, snap.market);
  const flash = new Map<string, Direction>();
  if (!fromCache && !state.fromCache) {
    for (const item of snap.watchlist) {
      const price = watchPrice(item);
      const previous = state.prices.get(item.symbol);
      if (price !== null && previous !== undefined && previous !== null && price !== previous) flash.set(item.symbol, price > previous ? "up" : "down");
    }
  }
  state.prices = new Map(snap.watchlist.map(item => [item.symbol, watchPrice(item)]));
  state.snap = snap;
  state.fromCache = fromCache;
  render(flash);
}

// ---------- polling ----------

function schedule() {
  clearTimeout(state.pollTimer);
  if (document.visibilityState !== "visible") return;
  state.pollTimer = setTimeout(poll, (state.snap?.pending ?? 0) > 0 ? POLL_BUSY : POLL_IDLE);
}

function showRefreshError(error: unknown) {
  state.error = (error as Error).message;
  state.signature = "";
  renderStatus();
  renderRows(new Map());
}

async function poll(): Promise<void> {
  clearTimeout(state.pollTimer);
  if (state.inflight) {
    state.dirty = true;
    return;
  }
  state.inflight = true;
  state.dirty = false;
  const region = state.region;
  try {
    const snap = await api<Snapshot>(`./api/snapshot?region=${encodeURIComponent(region)}`);
    state.error = null;
    state.lastOk = Date.now();
    if (region === state.region) {
      const signature = JSON.stringify({ ...snap, fetchedAt: null, pending: null });
      if (signature === state.signature && !state.fromCache) {
        state.snap = snap;
        renderStatus();
      } else {
        state.signature = signature;
        applySnapshot(snap);
        writeJson(CACHE_KEY, { savedAt: Date.now(), snap });
      }
    }
  } catch (error) {
    showRefreshError(error);
  } finally {
    state.inflight = false;
    if (region !== state.region || state.dirty) void poll();
    else schedule();
  }
}

function post<T>(path: string, body?: unknown): Promise<T> {
  return api<T>(path, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(body ?? {}),
  });
}

// ---------- interactions ----------

function hideSearchResults() {
  state.searchSeq++;
  clearTimeout(state.searchTimer);
  const box = document.getElementById("search-results");
  if (box) {
    box.hidden = true;
    box.replaceChildren();
  }
}

function showToast(text: string) {
  clearTimeout(state.toastTimer);
  const bar = $("watch-toast");
  bar.replaceChildren(el("span", "", text));
  bar.hidden = false;
  state.toastTimer = setTimeout(() => {
    bar.hidden = true;
  }, 4500);
}

async function runNameSearch(raw: string) {
  const q = raw.trim();
  const box = document.getElementById("search-results");
  if (!box) return;
  if (!q || /[\s,，、;；]/.test(q) || EXACT_CODE_RE.test(q)) {
    hideSearchResults();
    return;
  }
  const seq = ++state.searchSeq;
  try {
    const res = await api<{ query: string; results: SearchHit[] }>(`./api/search?q=${encodeURIComponent(q)}`);
    if (seq !== state.searchSeq) return;
    if (!res.results.length) {
      hideSearchResults();
      return;
    }
    box.replaceChildren();
    for (const hit of res.results) {
      const btn = el("button", "search-item");
      btn.type = "button";
      btn.setAttribute("role", "option");
      btn.dataset.pick = hit.symbol;
      const left = el("span", "sname", hit.name);
      const right = el("span", "scode", `${hit.symbol} · ${WATCH_REGION_NAMES[hit.region] || hit.region}`);
      btn.append(left, right);
      box.append(btn);
    }
    box.hidden = false;
  } catch {
    if (seq === state.searchSeq) hideSearchResults();
  }
}

function setAddForm(open: boolean) {
  $("add-form").hidden = !open;
  $("add-toggle").setAttribute("aria-expanded", String(open));
  if (!open) hideSearchResults();
  if (open) $<HTMLInputElement>("symbol-input").focus();
}

function showUndo(symbol: string, label: string) {
  clearTimeout(state.undoTimer);
  const bar = $("watch-undo");
  const button = el("button", "", "撤销");
  button.type = "button";
  button.dataset.undo = symbol;
  bar.replaceChildren(el("span", "", `已移除 ${label}`), button);
  bar.hidden = false;
  state.undoTimer = setTimeout(() => {
    bar.hidden = true;
  }, 6000);
}

function hideUndo() {
  clearTimeout(state.undoTimer);
  $("watch-undo").hidden = true;
}

async function changeWatchlist(op: "add" | "remove", symbols: string[], label?: string) {
  if (state.saving) return;
  state.saving = true;
  const message = $("add-message");
  const submit = document.getElementById("add-submit") as HTMLButtonElement | null;
  const removingRow = op === "remove" && symbols.length === 1
    ? document.querySelector<HTMLTableRowElement>(`#rows tr[data-symbol="${escapeCssAttr(symbols[0])}"]`)
    : null;
  if (op === "add") {
    if (submit) submit.disabled = true;
    message.className = "add-message";
    message.textContent = "正在保存…";
  } else {
    removingRow?.classList.add("is-removing");
    hideUndo();
  }
  try {
    await post("./api/watchlist", { op, symbols });
    if (op === "add") {
      $<HTMLInputElement>("symbol-input").value = "";
      message.textContent = "";
      setAddForm(false);
    } else if (symbols.length === 1) {
      if (state.expanded && symbols.includes(state.expanded)) state.expanded = null;
      showUndo(symbols[0], label || symbols[0]);
    } else if (op === "remove" && state.expanded && symbols.includes(state.expanded)) {
      state.expanded = null;
    }
    await poll();
  } catch (error) {
    removingRow?.classList.remove("is-removing");
    const reason = (error as Error).message;
    if (op === "add" && !$("add-form").hidden) {
      message.className = "add-message error";
      message.textContent = reason;
    } else {
      const notice = $("watch-error");
      notice.textContent = `${op === "add" ? "添加失败" : "删除失败"}：${reason}`;
      notice.hidden = false;
      setTimeout(() => {
        notice.hidden = true;
      }, 6000);
    }
  } finally {
    if (submit) submit.disabled = false;
    state.saving = false;
  }
}

function selectRegion(region: Region, focus = false) {
  if (region === state.region) return;
  state.region = region;
  savePrefs();
  renderMarket();
  if (focus) document.querySelector<HTMLButtonElement>(`.tab[data-region="${region}"]`)?.focus();
  void poll();
}

const closest = <T extends Element>(event: Event, selector: string) => (event.target as Element | null)?.closest<T>(selector) ?? null;

$("add-toggle").addEventListener("click", () => setAddForm(Boolean($("add-form").hidden)));
$("add-cancel").addEventListener("click", () => setAddForm(false));
$("add-form").addEventListener("submit", event => {
  event.preventDefault();
  const symbols = $<HTMLInputElement>("symbol-input").value.split(/[\s,，、;；]+/).map(value => value.trim()).filter(Boolean);
  if (symbols.length) void changeWatchlist("add", symbols);
});
$("symbol-input").addEventListener("input", () => {
  hideSearchResults();
  const value = $<HTMLInputElement>("symbol-input").value;
  const q = value.trim();
  if (!q || /[\s,，、;；]/.test(q) || EXACT_CODE_RE.test(q)) {
    return;
  }
  state.searchTimer = setTimeout(() => { void runNameSearch(value); }, 250);
});
document.getElementById("search-results")?.addEventListener("click", event => {
  const btn = closest<HTMLButtonElement>(event, "button[data-pick]");
  if (!btn?.dataset.pick) return;
  hideSearchResults();
  void changeWatchlist("add", [btn.dataset.pick]);
});
$("symbol-input").addEventListener("keydown", event => {
  if (event.key === "Escape") setAddForm(false);
});
$("refresh").addEventListener("click", async () => {
  if (state.refreshing) return;
  const button = $<HTMLButtonElement>("refresh");
  state.refreshing = true;
  button.disabled = true;
  button.classList.add("busy");
  try {
    await post("./api/refresh");
    void poll();
  } catch (error) {
    button.classList.remove("busy");
    showRefreshError(error);
  } finally {
    state.refreshing = false;
    button.disabled = false;
  }
});
$("rhythm-action").addEventListener("click", () => {
  const snap = state.snap;
  if (!snap || !snap.watchlist.length) return;
  const rhythm = detectRhythm(snap);
  if (!rhythm) return;
  const syms = snap.watchlist.map(w => `${w.quote?.name || w.symbol}(${w.symbol})`).join("、");
  const prompts: Record<RhythmId, string> = {
    intraday: `现在是盘中交易时段，请帮我快速排查我的自选股（${syms}）中是否有显著放量、异动或触及关键价位的标的，重点说明原因。`,
    pre: `现在是盘前时段，请帮我梳理我的自选股（${syms}）今日需要关注的隔夜动态、公告或事件催化。`,
    post: `请结合今日行情做盘后复盘：对比大盘强弱，指出我的自选股（${syms}）里今天变化最显著的标的与原因。`,
    closed: `现在是休市时段，请帮我对我的自选股（${syms}）做一次财报质量、估值水位与风险排雷体检，挑出最值得重点跟踪的 2-3 只。`,
  };
  copyPrompt(prompts[rhythm.id], `已复制「${rhythm.label}」提示词`);
});
$("watch-focus").addEventListener("click", event => {
  const pill = closest<HTMLButtonElement>(event, "button[data-focus]");
  const sym = pill?.dataset.focus;
  if (!sym) return;
  const escaped = escapeCssAttr(sym);
  toggleExpanded(sym, `#watch-focus button[data-focus="${escaped}"]`);
  document.querySelector<HTMLElement>(`tr.watch-row[data-symbol="${escaped}"]`)?.scrollIntoView({ behavior: "smooth", block: "nearest" });
});
$("watch-compare").addEventListener("click", event => {
  if (closest(event, "button[data-compare-clear]")) {
    state.selected.clear();
    renderRows(new Map());
    $("add-toggle").focus();
    return;
  }
  if (closest(event, "button[data-compare-copy]")) {
    const snap = state.snap;
    if (!snap) return;
    const picked = snap.watchlist.filter(item => state.selected.has(item.symbol));
    if (picked.length < 2) return;
    const desc = picked.map(item => {
      const fresh = !state.fromCache && !state.error && !item.quoteError && !item.quote?.stale;
      const px = fresh ? watchPrice(item) : null;
      const ccy = currencySymbol(item.region);
      const digits = priceDigits(item.symbol, item.region, px, false);
      const trend = fresh && !item.trendError ? item.trend : null;
      const parts: string[] = [];
      if (px !== null) {
        if (item.region === "fund") {
          const navDate = item.quote?.nav_date ? `，净值日 ${item.quote.nav_date}` : "";
          parts.push(`单位净值 ${fmtCurrencyPrice(px, ccy, digits)}${navDate}`);
        } else {
          parts.push(`现价 ${fmtCurrencyPrice(px, ccy, digits)}`);
        }
      }
      const change = periodChange(trend);
      const start = trend?.[0]?.date;
      const end = trend?.[trend.length - 1]?.date;
      if (change !== null && start && end) parts.push(`${start} 至 ${end} ${fmtPct(change)}`);
      return `${item.quote?.name || item.symbol}（${item.symbol}${parts.length ? `，${parts.join("，")}` : ""}）`;
    }).join("、");
    const prompt = `请用 compare_stocks 横向对比这 ${picked.length} 只标的：${desc}。统一货币与统计口径，比较估值、成长、盈利能力与风险差异，给出各自适用场景。`;
    copyPrompt(prompt, `已复制 ${picked.length} 只标的的横向对比提示词`);
  }
});
$("rows").addEventListener("click", event => {
  const presetBtn = closest<HTMLButtonElement>(event, "button[data-preset]");
  if (presetBtn?.dataset.preset) {
    const preset = EMPTY_PRESETS.find(p => p.id === presetBtn.dataset.preset);
    if (preset) void changeWatchlist("add", preset.symbols);
    return;
  }
  const selectBtn = closest<HTMLButtonElement>(event, "button[data-select]");
  if (selectBtn?.dataset.select) {
    const sym = selectBtn.dataset.select;
    if (state.selected.has(sym)) state.selected.delete(sym);
    else state.selected.add(sym);
    renderRows(new Map());
    document.querySelector<HTMLElement>(`#rows button[data-select="${escapeCssAttr(sym)}"]`)?.focus();
    return;
  }
  const expandBtn = closest<HTMLButtonElement>(event, "button[data-expand]");
  if (expandBtn?.dataset.expand) {
    const sym = expandBtn.dataset.expand;
    toggleExpanded(sym, `#rows button[data-expand="${escapeCssAttr(sym)}"]`);
    return;
  }
  const analyze = closest<HTMLButtonElement>(event, "button[data-analyze]");
  if (analyze?.dataset.analyze) {
    const sym = analyze.dataset.analyze;
    const item = state.snap?.watchlist.find(w => w.symbol === sym);
    const label = analyze.dataset.label || sym;
    const rawMode = analyze.dataset.mode as PromptMode | undefined;
    const mode: PromptMode = rawMode && PROMPT_MODES.has(rawMode) ? rawMode : "full";
    const prompt = buildAnalyzePrompt(item, sym, label, mode);
    const modeLabel = mode === "anomaly" ? "异动归因" : mode === "action" ? "关键位评估" : "分析";
    copyPrompt(prompt, `已复制 ${label} ${modeLabel}提示词`);
    return;
  }
  const alertBtn = closest<HTMLButtonElement>(event, "button[data-alert]");
  if (alertBtn?.dataset.alert && typeof window.prompt === "function") {
    const sym = alertBtn.dataset.alert;
    const cur = state.alerts[sym] || {};
    const curStr = [cur.above !== undefined ? `>=${cur.above}` : "", cur.below !== undefined ? `<=${cur.below}` : ""].filter(Boolean).join(", ");
    const input = window.prompt(`设置 ${alertBtn.dataset.label || sym} 价格提醒（格式：>=1800 或 <=1500，可逗号同填，留空清除）`, curStr);
    if (input !== null) {
      const trimmed = input.trim();
      if (!trimmed) {
        delete state.alerts[sym];
        savePrefs();
        renderRows(new Map());
      } else {
        const next: PriceAlert = {};
        let invalid = false;
        const parts = trimmed.split(/[,，;；]+/).map(s => s.trim()).filter(Boolean);
        for (const part of parts) {
          const up = /^>=?\s*(\d+(?:\.\d+)?)$/.exec(part);
          const dn = /^<=?\s*(\d+(?:\.\d+)?)$/.exec(part);
          if (up) {
            const val = Number(up[1]);
            if (!Number.isFinite(val) || val <= 0) invalid = true;
            else next.above = val;
          } else if (dn) {
            const val = Number(dn[1]);
            if (!Number.isFinite(val) || val <= 0) invalid = true;
            else next.below = val;
          } else {
            invalid = true;
          }
        }
        if (invalid || (next.above === undefined && next.below === undefined)) {
          showToast("提醒格式无效，示例：>= 1800, <= 1500（已保留原设置）");
        } else {
          state.alerts[sym] = next;
          savePrefs();
          renderRows(new Map());
        }
      }
    }
    return;
  }
  const groupBtn = closest<HTMLButtonElement>(event, "button[data-group]");
  if (groupBtn?.dataset.group && typeof window.prompt === "function") {
    const sym = groupBtn.dataset.group;
    const input = window.prompt(`设置 ${groupBtn.dataset.label || sym} 自选分组（如 持仓 / 观察 / 核心，留空清除）`, state.groups[sym] || "");
    if (input !== null) {
      const trimmed = input.trim().slice(0, 16);
      if (trimmed) state.groups[sym] = trimmed;
      else delete state.groups[sym];
      savePrefs();
      renderFilters();
      renderRows(new Map());
    }
    return;
  }
  const remove = closest<HTMLButtonElement>(event, "button[data-remove]");
  if (remove?.dataset.remove) {
    void changeWatchlist("remove", [remove.dataset.remove], remove.dataset.label);
    return;
  }
  if (closest(event, "[data-action='open-add']")) {
    setAddForm(true);
    return;
  }
  const watchRow = closest<HTMLTableRowElement>(event, "tr.watch-row");
  if (watchRow?.dataset.symbol) toggleExpanded(watchRow.dataset.symbol);
});
$("watch-undo").addEventListener("click", event => {
  const button = closest<HTMLButtonElement>(event, "button[data-undo]");
  if (!button?.dataset.undo) return;
  hideUndo();
  void changeWatchlist("add", [button.dataset.undo]);
});
$("filters").addEventListener("click", event => {
  const chip = closest<HTMLButtonElement>(event, "button[data-filter]");
  const filter = chip?.dataset.filter;
  if (!filter || (filter !== "all" && !isWatchRegion(filter) && !isGroupFilter(filter))) return;
  state.filter = filter;
  savePrefs();
  renderFilters();
  renderRows(new Map());
});
document.querySelector(".quotes thead")?.addEventListener("click", event => {
  const key = closest<HTMLButtonElement>(event, "button[data-sort]")?.dataset.sort as SortKey | undefined;
  if (!key || !SORT_KEYS.has(key)) return;
  // Each column cycles: descending → ascending → saved order.
  if (key === "order" || (state.sort.key === key && state.sort.dir < 0)) state.sort = { key: "order", dir: -1 };
  else if (state.sort.key === key) state.sort = { key, dir: -1 };
  else state.sort = { key, dir: 1 };
  savePrefs();
  renderRows(new Map());
});
$("ribbon").addEventListener("scroll", updateRibbonNav, { passive: true });
window.addEventListener("resize", updateRibbonNav);
$("ribbon-wrap").addEventListener("click", event => {
  const nav = closest<HTMLButtonElement>(event, ".ribbon-nav");
  if (nav) $("ribbon").scrollBy({ left: Number(nav.dataset.step) * $("ribbon").clientWidth * 0.8, behavior: "smooth" });
});
$("ribbon").addEventListener("click", event => {
  const region = closest<HTMLButtonElement>(event, ".tile[data-region]")?.dataset.region;
  if (!isRegion(region)) return;
  selectRegion(region);
  document.querySelector(".market")?.scrollIntoView({ behavior: "smooth", block: "start" });
});
$("market-tabs").addEventListener("click", event => {
  const region = closest<HTMLButtonElement>(event, ".tab[data-region]")?.dataset.region;
  if (isRegion(region)) selectRegion(region);
});
$("market-tabs").addEventListener("keydown", event => {
  const index = REGIONS.indexOf(state.region);
  const next = ({ ArrowRight: index + 1, ArrowLeft: index - 1, Home: 0, End: REGIONS.length - 1 } as Record<string, number>)[event.key];
  if (next === undefined) return;
  event.preventDefault();
  selectRegion(REGIONS[(next + REGIONS.length) % REGIONS.length], true);
});

// Host theme: the parent dsh shell posts its scheme and palette tokens.
const initialTheme = new URLSearchParams(location.search).get("theme");
if (initialTheme === "light" || initialTheme === "dark") document.documentElement.dataset.theme = initialTheme;
window.addEventListener("message", (event: MessageEvent<{ type?: string; scheme?: string; palette?: Record<string, unknown>; pluginPage?: unknown }>) => {
  if (event.origin !== location.origin || event.source !== window.parent) return;
  const message = event.data;
  if (!message || message.type !== "stock-analysis:theme" || (message.scheme !== "light" && message.scheme !== "dark")) return;
  document.documentElement.dataset.theme = message.scheme;
  state.pluginPage = message.pluginPage === true;
  renderVersion();
  for (const key of ["bg", "surface", "surfaceSubtle", "text", "muted", "border", "accent", "onAccent"]) {
    const value = message.palette?.[key];
    const property = key.replace(/[A-Z]/g, letter => `-${letter.toLowerCase()}`);
    if (typeof value === "string" && value.length < 300) document.documentElement.style.setProperty(`--${property}`, value);
    else document.documentElement.style.removeProperty?.(`--${property}`);
  }
});
$("update").addEventListener("click", event => {
  if (!state.pluginPage) return;
  event.preventDefault();
  window.parent.postMessage({ type: "stock-analysis:open-plugin" }, location.origin);
});

document.addEventListener("visibilitychange", () => {
  if (document.visibilityState === "visible") void poll();
  else clearTimeout(state.pollTimer);
});

const prefs = readJson<{ region?: unknown; sort?: { key?: unknown; dir?: unknown }; filter?: unknown; groups?: Record<string, string>; alerts?: Record<string, PriceAlert> }>(PREF_KEY);
if (prefs) {
  if (isRegion(prefs.region)) state.region = prefs.region;
  if (SORT_KEYS.has(prefs.sort?.key as SortKey) && (prefs.sort?.dir === 1 || prefs.sort?.dir === -1)) state.sort = { key: prefs.sort.key as SortKey, dir: prefs.sort.dir };
  if (prefs.filter === "all" || isWatchRegion(prefs.filter) || isGroupFilter(prefs.filter)) state.filter = prefs.filter;
  if (prefs.groups && typeof prefs.groups === "object") state.groups = prefs.groups;
  if (prefs.alerts && typeof prefs.alerts === "object") state.alerts = prefs.alerts;
}
const cached = readJson<{ savedAt: number; snap: Snapshot }>(CACHE_KEY);
if (cached?.snap && Date.now() - cached.savedAt < CACHE_TTL && cached.snap.market?.region === state.region) applySnapshot(cached.snap, true);
else render();
void poll();

export {};
