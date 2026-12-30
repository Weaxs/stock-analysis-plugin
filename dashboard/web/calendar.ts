import { el, openSubpage } from "./dom.js";
import { fixed } from "./format.js";
import { api } from "./io.js";

export interface MarketCalendarDay {
  date: string;
  day: number;
  weekday: string;
  is_today: boolean;
  count: number;
}

export interface MarketCalendarEvent {
  date: string;
  category: "unlock" | "earnings" | "dividend";
  symbol: string;
  name: string;
  title: string;
  detail: string;
  status: string;
  source: string;
  in_watchlist?: boolean;
  shares_wan?: number | null;
  market_cap_cny?: number | null;
  total_ratio_pct?: number | null;
  report_date?: string | null;
}

export interface MarketCalendarPayload {
  start_date: string;
  end_date: string;
  total_events: number;
  days: MarketCalendarDay[];
  events: MarketCalendarEvent[];
  warnings: string[];
}

type CategoryFilter = "all" | "watchlist" | "unlock" | "earnings" | "dividend";

const CATEGORY_LABELS: Record<CategoryFilter, string> = {
  all: "全部",
  watchlist: "自选",
  unlock: "解禁",
  earnings: "财报",
  dividend: "分红",
};

function fmtCapCny(val: number | null | undefined): string {
  if (val == null || !Number.isFinite(val)) return "—";
  if (val >= 1e8) return `${(val / 1e8).toFixed(2)} 亿`;
  if (val >= 1e4) return `${(val / 1e4).toFixed(0)} 万`;
  return `${val.toFixed(0)} 元`;
}

function fmtSharesWan(val: number | null | undefined): string {
  if (val == null || !Number.isFinite(val)) return "—";
  return fixed(val, 2);
}

function eventPrompt(ev: MarketCalendarEvent): string {
  if (ev.category === "unlock") {
    const bits = [
      ev.title,
      ev.shares_wan != null ? `解禁 ${fmtSharesWan(ev.shares_wan)} 万股` : "",
      ev.market_cap_cny != null ? `解禁市值约 ${fmtCapCny(ev.market_cap_cny)}` : "",
      ev.total_ratio_pct != null ? `占总股本 ${ev.total_ratio_pct.toFixed(2)}%` : "",
    ].filter(Boolean).join("，");
    return `请分析 ${ev.name}（${ev.symbol}）在 ${ev.date} 的限售股解禁事件（${bits}）：评估实际减持意愿、股东结构、历史解禁前后表现与流动性冲击，给出观察和应对建议。`;
  }
  if (ev.category === "earnings") {
    return `请结合 ${ev.name}（${ev.symbol}）在 ${ev.date} 的财报披露日程（${ev.detail}，${ev.status}），梳理市场当前一致预期、核心关注指标、可能的超预期/低于预期风险以及跟踪要点。`;
  }
  return `请分析 ${ev.name}（${ev.symbol}）在 ${ev.date} 的分红除权除息事件（${ev.detail}）：结合股息率、分红持续性与近期走势，评估填权概率与持有/观察建议。`;
}

function batchPrompt(dateStr: string, category: CategoryFilter, rows: MarketCalendarEvent[]): string {
  const label = CATEGORY_LABELS[category];
  const top = rows.slice(0, 8).map(ev => {
    if (ev.category === "unlock") {
      const cap = ev.market_cap_cny != null ? `（解禁 ${fmtCapCny(ev.market_cap_cny)}，占总股本 ${ev.total_ratio_pct?.toFixed(1) ?? "—"}%）` : "";
      return `${ev.name}(${ev.symbol})${cap}`;
    }
    return `${ev.name}(${ev.symbol}) ${ev.detail}`;
  }).join("、");
  return `请梳理 ${dateStr} 财经日历中的「${label}」重点事件（共 ${rows.length} 条，重点包括：${top}），筛选出对股价或板块影响最大的 3~5 个标的，说明风险与机会以及盘面验证点。`;
}

let pending: { key: string; request: Promise<MarketCalendarPayload> } | undefined;
export function loadCalendar(key: string, signal?: AbortSignal) {
  if (key && pending?.key === key) return pending.request;
  const request = api<MarketCalendarPayload>("./api/calendar?days=7", { signal });
  if (key && !signal) {
    pending = { key, request };
    const clear = () => { if (pending?.request === request) pending = undefined; };
    request.then(clear, clear);
  }
  return request;
}

export function showMarketCalendar(onAsk: (prompt: string) => void, key = "", onLoaded?: (key: string, events: MarketCalendarEvent[]) => void) {
  const controller = new AbortController();
  const subtitle = el("span", "fin-note", "未来 7 日 · 东方财富");
  const page = openSubpage({
    title: "财经日历",
    subtitle,
    ariaLabel: "未来 7 日财经日历",
    className: "cal-page",
    onClose: () => controller.abort(),
  });

  const body = el("div", "fin-body cal-body");
  body.setAttribute("aria-live", "polite");
  body.append(el("p", "fin-note", "正在加载未来 7 日财经日历…"));
  page.card.append(body);

  async function load() {
    try {
      const data = await loadCalendar(key, controller.signal);
      if (controller.signal.aborted) return;
      onLoaded?.(key, data.events);
      render(data);
    } catch (error) {
      if (controller.signal.aborted) return;
      const retry = el("button", "", "重试");
      retry.onclick = () => {
        body.replaceChildren(el("p", "fin-note", "正在加载未来 7 日财经日历…"));
        void load();
      };
      body.replaceChildren(el("p", "fin-warning", (error as Error).message), retry);
    }
  }

  function render(data: MarketCalendarPayload) {
    const watched = data.events.filter(e => e.in_watchlist);
    const watchedDates = new Set(watched.map(e => e.date));
    subtitle.textContent = `A 股 · 未来 ${data.days.length} 天共 ${data.total_events} 项 · 自选 ${watched.length} 项`;
    const firstWatch = data.days.find(day => watchedDates.has(day.date));
    let selectedDate = firstWatch?.date ?? data.days.find(d => d.count > 0)?.date ?? data.days[0]?.date ?? "";
    let selectedCategory: CategoryFilter = firstWatch ? "watchlist" : "all";

    const timeline = el("div", "cal-timeline");
    const toolbar = el("div", "cal-toolbar");
    const catTabs = el("div", "cal-cats");
    const askAllBtn = el("button", "cal-ask-btn", "✦ 研究全部");
    toolbar.append(catTabs, askAllBtn);
    const tableWrap = el("div", "cal-table-wrap");
    const warnWrap = el("div");
    for (const w of data.warnings) warnWrap.append(el("p", "fin-warning", w));

    body.replaceChildren(timeline, toolbar, tableWrap, warnWrap);

    // 1. Build 7-day circle buttons once so keyboard focus persists across day changes.
    const dayButtons = new Map<string, HTMLButtonElement>();
    for (const day of data.days) {
      const btn = el("button", "cal-day");
      btn.type = "button";
      btn.dataset.calDay = day.date;
      if (day.count > 0) btn.classList.add("has-events");
      const wk = el("span", "cal-wk", day.is_today ? "今" : day.weekday);
      const circle = el("span", "cal-num", String(day.day));
      const count = el("span", "cal-count", day.count ? day.count + " 项" : "—");
      if (watchedDates.has(day.date)) btn.classList.add("watched-day");
      btn.title = `${day.date}（周${day.weekday}）${day.count} 个事件`;
      btn.append(wk, circle, count);
      btn.onclick = () => {
        selectedDate = day.date;
        paint();
      };
      dayButtons.set(day.date, btn);
      timeline.append(btn);
    }

    function paint() {
      for (const [dateStr, btn] of dayButtons) {
        btn.setAttribute("aria-pressed", String(dateStr === selectedDate));
      }

      // 2. Category filter tabs with counts for selected day (preserve keyboard focus when rebuilding).
      const activeEl = typeof document !== "undefined" ? (document.activeElement as HTMLElement | null) : null;
      const focusedCat = activeEl && activeEl.className?.includes("cal-cat") && activeEl.dataset?.calCat
        ? activeEl.dataset.calCat
        : null;

      const dayEvents = data.events.filter(ev => ev.date === selectedDate);
      const counts: Record<CategoryFilter, number> = {
        all: dayEvents.length,
        watchlist: dayEvents.filter(ev => ev.in_watchlist).length,
        unlock: dayEvents.filter(ev => ev.category === "unlock").length,
        earnings: dayEvents.filter(ev => ev.category === "earnings").length,
        dividend: dayEvents.filter(ev => ev.category === "dividend").length,
      };

      const order: CategoryFilter[] = ["watchlist", "all", "earnings", "dividend", "unlock"];
      const visibleCats = order.filter(c => c === "all" ? dayEvents.length > 0 : counts[c] > 0);
      if (!visibleCats.includes(selectedCategory)) {
        selectedCategory = visibleCats[0] ?? "all";
      }

      catTabs.replaceChildren();
      let restoreCatBtn: HTMLButtonElement | null = null;
      let activeCatBtn: HTMLButtonElement | null = null;
      for (const cat of visibleCats) {
        const btn = el("button", "cal-cat", `${CATEGORY_LABELS[cat]} ${counts[cat]}`);
        btn.type = "button";
        btn.dataset.calCat = cat;
        btn.setAttribute("aria-pressed", String(cat === selectedCategory));
        btn.onclick = () => {
          selectedCategory = cat;
          paint();
        };
        if (focusedCat === cat) restoreCatBtn = btn;
        if (cat === selectedCategory) activeCatBtn = btn;
        catTabs.append(btn);
      }
      if (focusedCat) (restoreCatBtn ?? activeCatBtn)?.focus?.();

      const rows = selectedCategory === "all"
        ? dayEvents
        : selectedCategory === "watchlist"
          ? dayEvents.filter(ev => ev.in_watchlist)
          : dayEvents.filter(ev => ev.category === selectedCategory);

      askAllBtn.hidden = rows.length === 0;
      askAllBtn.onclick = () => {
        if (!rows.length) return;
        page.close();
        onAsk(batchPrompt(selectedDate, selectedCategory, rows));
      };

      // 3. Events table
      tableWrap.replaceChildren();
      if (!rows.length) {
        tableWrap.append(el("p", "fin-note cal-empty", `${selectedDate} 暂无符合条件的财经事件`));
        return;
      }

      const isUnlockTable = selectedCategory === "unlock" || rows.every(r => r.category === "unlock");
      const table = el("table", "cal-table");
      const thead = el("thead");
      const headRow = el("tr");
      const cols = isUnlockTable
        ? ["股票", "解禁股份类型", "数量（万股）", "解禁市值", "占总股本", ""]
        : ["股票", "事项", "详情", ""];
      for (const c of cols) headRow.append(el("th", c.includes("数量") || c.includes("市值") || c.includes("股本") ? "cal-num-col" : "", c));
      thead.append(headRow);

      const tbody = el("tbody");
      for (const ev of rows) {
        const tr = el("tr");
        if (ev.in_watchlist) tr.classList.add("is-watched");

        const stockTd = el("td", "cal-stock-cell");
        const stockWrap = el("div", "cal-stock");
        stockWrap.append(el("strong", "", ev.name), el("span", "cal-code", ev.symbol));
        if (ev.in_watchlist) stockWrap.append(el("span", "cal-watch-tag", "自选"));
        stockTd.append(stockWrap);
        tr.append(stockTd);

        if (isUnlockTable) {
          tr.append(
            el("td", "cal-type-cell", ev.title),
            el("td", "cal-num-col", fmtSharesWan(ev.shares_wan)),
            el("td", "cal-num-col", fmtCapCny(ev.market_cap_cny)),
            el("td", "cal-num-col", ev.total_ratio_pct != null ? `${ev.total_ratio_pct.toFixed(2)}%` : "—"),
          );
        } else {
          const tagTd = el("td", "cal-nowrap");
          tagTd.append(el("span", `cal-kind-tag is-${ev.category}`, ev.status || CATEGORY_LABELS[ev.category]));
          tr.append(
            tagTd,
            el("td", "cal-detail-cell", ev.detail),
          );
        }

        const actTd = el("td", "cal-act");
        const studyBtn = el("button", "cal-study-btn", "研究");
        studyBtn.type = "button";
        studyBtn.onclick = () => {
          page.close();
          onAsk(eventPrompt(ev));
        };
        actTd.append(studyBtn);
        tr.append(actTd);

        tbody.append(tr);
      }

      table.append(thead, tbody);
      tableWrap.append(table);
    }

    paint();
  }

  void load();
}
