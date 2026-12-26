import type { AnnualRow, CalendarEvent, ValuationMetric } from "../fundamentals.js";
import { el, svgEl } from "./dom.js";
import { fixed } from "./format.js";
import { api } from "./io.js";

interface Details {
  warnings: string[];
  source?: string;
  events?: CalendarEvent[];
  reportPeriods?: string[];
  asOf?: string;
  metrics?: Partial<Record<"pe_ttm" | "pb", ValuationMetric>>;
  sampling?: string;
  shareBasis?: string;
  periods?: AnnualRow[];
  currency?: string;
}

const note = (text: string) => el("p", "fin-note", text);

function calendar(body: HTMLElement, data: Details) {
  if (data.reportPeriods?.length) body.append(note("查询报告期 " + data.reportPeriods.join("、")));
  for (const event of data.events ?? []) {
    const row = el("div", "fin-event");
    const info = el("div");
    info.append(el("strong", "", event.name), note(event.source));
    row.append(el("time", "", event.date), info, el("span", "", event.status));
    body.append(row);
  }
  if (!data.events?.length) body.append(el("p", "", "当前没有可展示的事件"));
  body.append(note("分红展示查询日起的除息事件，有派息日时另列。A 股派息日请查原公告。预约及预计日期可能变更。" + (data.asOf ? " 分红查询日 " + data.asOf : "")));
}

function valuation(body: HTMLElement, data: Details) {
  body.append(note("近五年 · 分位为正值样本中不高于当前值的比例"));
  for (const [key, label] of [["pe_ttm", "市盈率 PE-TTM"], ["pb", "市净率 PB"]] as const) {
    const metric = data.metrics?.[key];
    const section = el("section", "fin-metric");
    section.append(el("strong", "", label + (metric?.current != null ? "  " + fixed(metric.current, 2) + " 倍" : "")));
    if (metric?.percentile != null) {
      section.append(el("b", "", "分位 " + fixed(metric.percentile, 1) + "%"));
      const bar = el("div", "fin-bar");
      const marker = el("i");
      marker.style.left = metric.percentile + "%";
      bar.append(marker);
      const bands = el("div", "fin-bands");
      for (const p of [10, 25, 50, 75, 90]) {
        const cell = el("span", "", "P" + p);
        cell.append(el("strong", "", metric.bands[p] != null ? fixed(metric.bands[p], 2) : "—"));
        bands.append(cell);
      }
      section.append(bar, bands);
    } else {
      section.append(note("分位不可用，当前值非正或缺少有效数据"));
    }
    if (metric?.window_start) section.append(note(metric.window_start + " 至 " + metric.window_end + " · " + metric.samples + " 个正值样本"));
    body.append(section);
  }
  if (data.sampling === "weekly") {
    const basis = data.shareBasis === "weighted_diluted_shares" ? "加权平均稀释股数"
      : data.shareBasis === "cover_shares_outstanding" ? "报告封面披露的在外股数" : "股本口径未提供";
    body.append(note("周度估算，使用 SEC 财报和周收盘价 · " + basis + "。多股类公司按同一股价估算总市值。"));
  }
  if (data.source) body.append(note(data.source));
}

function annualCharts(body: HTMLElement, data: Details) {
  const periods = data.periods ?? [];
  body.append(note("年度报告 · 缺失值以 — 标注，不跨缺口连线 · " + data.source));
  const missing: string[] = [];
  for (const [field, label] of [
    ["total_revenue", "营业收入"], ["net_income", "净利润"], ["net_profit_margin", "净利率"],
    ["gross_margin", "毛利率"], ["roe", "净资产收益率"], ["debt_ratio", "资产负债率"],
  ] as const) {
    const values = periods.map(row => row[field]);
    const numbers = values.filter((v): v is number => v !== null);
    if (!numbers.length) { missing.push(label); continue; }
    const amounts = field === "total_revenue" || field === "net_income";
    const largest = Math.max(...numbers.map(Math.abs));
    const [unit, scale] = largest >= 1e11 ? ["十亿", 1e9] : largest >= 1e8 ? ["亿", 1e8] : largest >= 1e6 ? ["百万", 1e6] : largest >= 1e4 ? ["万", 1e4] : ["", 1];
    const section = el("section", "fin-metric");
    section.append(el("strong", "", label + (amounts ? "（" + unit + " " + data.currency + "）" : "（%）")));
    const lo = Math.min(...numbers), hi = Math.max(...numbers);
    const plot = svgEl("svg", { viewBox: "0 0 300 52", "aria-hidden": "true" });
    const axis = el("div", "fin-labels");
    let last: { x: number; y: number } | undefined;
    values.forEach((v, i) => {
      const x = 300 * (i + .5) / periods.length;
      const cell = el("span", "", periods[i].date.slice(0, 4));
      cell.title = periods[i].date + " · " + (v == null ? "缺失" : v + (amounts ? " " + data.currency : "%"));
      cell.append(el("strong", "", v == null ? "—" : fixed(amounts ? v / scale : v, 2)));
      axis.append(cell);
      if (v == null) { last = undefined; return; }
      const y = hi === lo ? 26 : 46 - 40 * (v - lo) / (hi - lo);
      if (last) plot.append(svgEl("line", { x1: last.x, y1: last.y, x2: x, y2: y, stroke: "currentColor", "stroke-width": 1.5 }));
      plot.append(svgEl("circle", { cx: x, cy: y, r: 2.5, fill: "currentColor" }));
      last = { x, y };
    });
    section.append(plot, axis);
    body.append(section);
  }
  if (missing.length) body.append(note("缺失指标 · " + missing.join("、")));
}

export function showFundamentals(symbol: string) {
  const dialog = el("dialog", "fin-dialog");
  const controller = new AbortController();
  dialog.setAttribute("aria-label", symbol + " 财务与日历");
  const head = el("div", "fin-head");
  const close = el("button", "", "关闭");
  close.onclick = () => dialog.close();
  head.append(el("strong", "", symbol + " · 财务与日历"), close);
  const tabs = el("div", "fin-tabs");
  const body = el("div", "fin-body");
  body.setAttribute("aria-live", "polite");
  // Each panel owns its response, even if tabs change while the provider is running.
  const views = [["calendar", "财报分红", calendar], ["valuation", "估值分位", valuation], ["financials", "财务趋势", annualCharts]] as const;
  for (const [view, label, render] of views) {
    const tab = el("button", "", label);
    const panel = el("div");
    panel.hidden = true;
    tab.onclick = async () => {
      for (const button of tabs.children) button.setAttribute("aria-pressed", String(button === tab));
      for (const child of body.children) (child as HTMLElement).hidden = child !== panel;
      if (panel.childElementCount) return;
      panel.replaceChildren(note("正在查询" + label + "…"));
      try {
        const data = await api<Details>("./api/fundamentals?symbol=" + encodeURIComponent(symbol) + "&view=" + view, { signal: controller.signal });
        panel.replaceChildren();
        render(panel, data);
        for (const warning of data.warnings) panel.append(el("p", "fin-warning", warning));
      } catch (error) {
        if (controller.signal.aborted) return;
        const retry = el("button", "", "重试");
        retry.onclick = () => { panel.replaceChildren(); tab.click(); };
        panel.replaceChildren(el("p", "fin-warning", (error as Error).message), retry);
      }
    };
    tabs.append(tab);
    body.append(panel);
  }
  dialog.append(head, tabs, body);
  dialog.onclose = () => { controller.abort(); dialog.remove(); };
  document.body.append(dialog);
  dialog.showModal();
  tabs.querySelector("button")!.click();
}
