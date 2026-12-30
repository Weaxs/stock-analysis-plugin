import { el, skeleton } from "./dom.js";
import { clock, dir, fmtAmount, fmtPct, fmtPrice, fmtSigned, num } from "./format.js";
import { sparkCached } from "./spark.js";
import type { IndexRow, Phase, Region, Slot, Snapshot, Stats } from "./types.js";

export const REGION_NAMES: Record<Region, string> = { cn: "A股", hk: "港股", us: "美股", jp: "日股", kr: "韩股", tw: "台股" };
export const BREADTH_REGIONS = ["cn", "hk", "us"] as const;
export const INDEX_NAMES: Record<string, string> = {
  sh000001: "上证指数", sz399001: "深证成指", sz399006: "创业板指", sh000688: "科创50", sh000300: "沪深300", sh000016: "上证50",
  "^HSI": "恒生指数", "^HSCE": "国企指数", "^HSTECH": "恒生科技",
  "^DJI": "道琼斯", "^IXIC": "纳斯达克", "^GSPC": "标普500", "^RUT": "罗素2000",
  "^N225": "日经225", "^TOPX": "东证指数", "^KS11": "KOSPI", "^KQ11": "KOSDAQ", "^TWII": "台湾加权",
};

export function isStale(row: IndexRow): boolean {
  return Boolean(row.error && row.quote);
}

export function staleTitle(row: IndexRow): string {
  return `更新失败，显示上次报价${row.updatedAt ? `（${clock(row.updatedAt)}）` : ""}`;
}

export function groupByRegion(list: IndexRow[]): Map<Region, IndexRow[]> {
  const groups = new Map<Region, IndexRow[]>();
  for (const item of list) {
    const group = groups.get(item.region) ?? [];
    group.push(item);
    groups.set(item.region, group);
  }
  return groups;
}

export function breadthBar(up: number, flat: number, down: number): HTMLSpanElement {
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

export function statsCounts(stats: Stats): [number, number, number] {
  return [num(stats.up_count) ?? 0, num(stats.flat_count) ?? 0, num(stats.down_count) ?? 0];
}

export function panel(title: string, note: string): HTMLDivElement {
  const node = el("div", "panel");
  const head = el("div", "panel-head");
  head.append(el("h3", "", title));
  if (note) head.append(el("span", "", note));
  node.append(head);
  return node;
}

export function phaseNote(phase: Phase | null | undefined): string {
  if (!phase) return "";
  return [phase.phase_label, phase.local_time && `当地 ${phase.local_time.slice(11, 16)}`].filter(Boolean).join(" · ");
}

export function indexPanel(market: Snapshot["market"], phase: Phase | null | undefined): HTMLDivElement {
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

export function statsPanel(region: Region, slot: Slot<Stats> | undefined): HTMLDivElement {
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

export function sectorsPanel(slot: Snapshot["sectors"] | undefined): HTMLDivElement {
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

export function sessionPanel(region: Region, phase: Phase | null | undefined): HTMLDivElement {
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
