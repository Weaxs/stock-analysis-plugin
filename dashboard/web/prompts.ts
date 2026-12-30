import {
  currencySymbol,
  fmtPct,
  fmtPrice,
  num,
  periodChange,
  priceDigits,
  stamp,
} from "./format.js";
import { hasCurrentQuote } from "./types.js";
import type { Numeric, PriceAlert, PromptMode, WatchItem } from "./types.js";

export const STARTERS: ReadonlyArray<[string, string]> = [
  ["看懂一家公司", "我想看懂一家公司。先问我公司名称，再用财报解释它靠什么赚钱、近期变化、市场预期和最大风险，最后给出可跟踪的条件。"],
  ["检查持仓", "请先问我持有哪些标的以及各自权重，再检查集中度、重叠敞口和主要风险。不要把自选当作持仓。"],
  ["筛选股票", "先问我目标市场和筛选偏好，再用 stock-screener 列出符合条件的公司，说明筛选口径和数据缺失。"],
  ["复盘市场", "请用 market-review 复盘最近一个完成交易日的 A 股市场，指出影响判断的变化和后续验证条件。"],
];

export function fmtCurrencyPrice(value: Numeric, ccy: string, digits: number): string {
  return num(value) === null ? "—" : `${ccy}${fmtPrice(value, digits)}`;
}

export function formatAlertLevels(rule: PriceAlert | undefined, style: "prompt" | "badge"): string {
  if (!rule) return "";
  const sep = style === "prompt" ? " / " : "，";
  const up = style === "prompt" ? `上方 ${rule.above}` : `≥ ${rule.above}`;
  const dn = style === "prompt" ? `下方 ${rule.below}` : `≤ ${rule.below}`;
  return [rule.above !== undefined ? up : "", rule.below !== undefined ? dn : ""].filter(Boolean).join(sep);
}

export function formatQuoteMeta(item: WatchItem): { source?: string; timeLabel?: string } {
  const q = item.quote;
  const quotedAt = item.region === "fund" ? q?.nav_date : q?.as_of || q?.data_as_of;
  const timeLabel = quotedAt ? (item.region === "fund" ? `净值日 ${quotedAt}` : stamp(quotedAt)) : undefined;
  return { source: q?.source, timeLabel };
}

export function watchPrice(item: WatchItem): number | null {
  return num(item.region === "fund" ? item.quote?.nav : item.quote?.price);
}

export function alertHit(rule: PriceAlert | undefined, price: number | null): string | null {
  if (price === null || !rule) return null;
  if (typeof rule.above === "number" && Number.isFinite(rule.above) && price >= rule.above) return `触达 ≥ ${rule.above}`;
  if (typeof rule.below === "number" && Number.isFinite(rule.below) && price <= rule.below) return `触达 ≤ ${rule.below}`;
  return null;
}

export function quoteContext(item: WatchItem, includeQuote: boolean): string[] {
  if (!includeQuote || !hasCurrentQuote(item)) return [];
  const parts: string[] = [];
  const px = watchPrice(item);
  if (px !== null) {
    const value = fmtCurrencyPrice(px, currencySymbol(item.region), priceDigits(item.symbol, item.region, px, false));
    const dataTime = item.region === "fund" ? formatQuoteMeta(item).timeLabel : item.quote?.data_as_of || item.quote?.as_of;
    parts.push([item.region === "fund" ? `单位净值 ${value}` : `参考价 ${value}`, dataTime || "数据时间未知", item.quote?.source || "来源未知"].filter(Boolean).join("，"));
    if (num(item.quote?.change_pct) !== null) parts.push(`日涨跌 ${fmtPct(item.quote?.change_pct)}`);
  }
  const trend = item.trendError ? null : item.trend;
  const change = periodChange(trend);
  const start = trend?.[0]?.date;
  const end = trend?.[trend.length - 1]?.date;
  if (change !== null && start && end) parts.push(`${start} 至 ${end} ${fmtPct(change)}`);
  return parts;
}

export interface AnalyzePromptOptions {
  item: WatchItem | undefined;
  symbol: string;
  label: string;
  mode: PromptMode;
  includeQuote: boolean;
  rule: PriceAlert | undefined;
}

export function buildAnalyzePrompt({ item, symbol, label, mode, includeQuote, rule }: AnalyzePromptOptions): string {
  const parts = item ? quoteContext(item, includeQuote) : [];
  const levels = formatAlertLevels(rule, "prompt");
  if (levels) parts.push(`关注价位：${levels}`);
  const ctx = parts.length ? `（${parts.join("；")}）` : "";
  if (mode === "thesis") return `请用 thesis-review 复核我关注 ${label}（${symbol}）的理由${ctx}。若没有已确认的规则，先问我关注的原因，拟定验证和失效条件，等我确认再保存。`;
  if (mode === "anomaly") {
    return `请分析 ${label}（${symbol}）${ctx} 近期价格与量价异动的原因，核实公告时间和行业表现，区分事实和推断，证据不足就说明原因尚未证实。`;
  }
  if (mode === "action") {
    return `请评估 ${label}（${symbol}）${ctx} 当前的关键支撑位、压力位与观察条件，分别给出空仓观察与已持仓的应对思路。`;
  }
  return `请用 stock-analysis 全面分析 ${label}（${symbol}）${ctx}。`;
}
