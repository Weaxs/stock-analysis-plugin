import { callTool } from "../scripts/tool-calls.mjs";
import type { RunPy } from "./dashboard.js";

interface Disclosure {
  actual_date?: string;
  scheduled_date?: string;
  confirmation?: string;
  report_date?: string;
}
interface Dividend {
  ex_date?: string | null;
  payment_date?: string;
  status?: string;
  announcement_date?: string;
}

export interface ValuationMetric {
  current: number | null;
  percentile: number | null;
  samples: number;
  bands: Record<string, number>;
  window_start?: string;
  window_end?: string;
}

export interface AnnualRow {
  date: string;
  net_income: number | null;
  total_revenue: number | null;
  net_profit_margin: number | null;
  gross_margin: number | null;
  roe: number | null;
  debt_ratio: number | null;
}

interface ProviderData {
  currency?: string;
  periods?: Array<Partial<AnnualRow> & { currency?: string; report_date?: string; period_end?: string }>;
  metrics?: Partial<Record<"pe_ttm" | "pb", ValuationMetric>>;
  sampling?: string;
  source?: string;
  as_of?: string;
  warnings?: string[];
  disclosures?: Disclosure[];
  calendar?: Dividend[];
  upcoming?: Dividend[];
  share_basis?: string;
}

export interface CalendarEvent {
  date: string;
  name: string;
  status: string;
  source: string;
}

// A-share appointment lists require a specific reporting period. Include both
// the last quarter and the current one, whose appointments can already be public.
function reportDates() {
  const shanghai = new Date(Date.now() + 8 * 3600_000);
  const quarter = Math.floor(shanghai.getUTCMonth() / 3) + 1;
  // In April annual results and Q1 reports can be scheduled simultaneously.
  const windows = shanghai.getUTCMonth() === 3 ? [0, 1, 2] : [quarter - 1, quarter];
  return windows.map(q => new Date(Date.UTC(shanghai.getUTCFullYear(), q * 3, 0)).toISOString().slice(0, 10));
}

export async function loadFundamentals(code: string, view: string | null, run: RunPy) {
  if (/^(?:sh000\d{3}|sz399\d{3}|TIAA\d{6})$/.test(code)) {
    return { status: 400, value: { error: "该标的不支持个股财务分析" } };
  }
  const symbol = code.replace(/^(sh|sz|bj)(?=\d{6}$)/, "");
  const warnings: string[] = [];
  async function read(tool: string, params: Record<string, unknown>, label: string): Promise<ProviderData | null> {
    try {
      const data = JSON.parse(await callTool(tool, { symbol, ...params }, run));
      if (typeof data?.error === "string" && data.error.startsWith("Set SEC_USER_AGENT")) {
        warnings.push("美股估值需要配置 SEC_USER_AGENT");
        return null;
      }
      if (data && typeof data === "object" && !Array.isArray(data) && !data.error) {
        if (data.warnings?.length) warnings.push(label + "可能不完整，请核实原始公告和来源");
        return data;
      }
    } catch { /* Never forward Python errors, provider details or local paths. */ }
    warnings.push(label + "暂不可用");
    return null;
  }

  if (view === "financials") {
    const data = await read("get_financials", { periods: 5, annual: true }, "年报");
    const periods: AnnualRow[] = [];
    const rows = (data?.periods ?? []).map(row => ({ ...row, date: (row.report_date || row.period_end || "").slice(0, 10) }))
      .filter(row => /^\d{4}-\d{2}-\d{2}$/.test(row.date)).sort((a, b) => a.date.localeCompare(b.date));
    if (!rows.length) return { status: 502, value: { error: "缺少可核对报告期的年报数据" } };
    const currencies = new Set(rows.filter(row => row.net_income != null || row.total_revenue != null)
      .map(row => row.currency || (row.period_end ? data?.currency : null)));
    const currency = currencies.size === 1 ? [...currencies][0] : null;
    if (currencies.size && !currency) warnings.push("报告币种缺失或不一致，已隐藏金额");
    const value = (v?: number | null) => typeof v === "number" && Number.isFinite(v) ? v : null;
    // Historical margins are already percentages. Top-level snapshot ratios must not enter these series.
    for (const row of rows) {
      const previous = periods.at(-1);
      if (previous) {
        for (let year = Number(previous.date.slice(0, 4)) + 1; year < Number(row.date.slice(0, 4)); year++) {
          periods.push({ date: String(year), net_income: null, total_revenue: null, net_profit_margin: null, gross_margin: null, roe: null, debt_ratio: null });
        }
      }
      periods.push({ date: row.date, net_income: currency ? value(row.net_income) : null,
        total_revenue: currency ? value(row.total_revenue) : null, net_profit_margin: value(row.net_profit_margin), gross_margin: value(row.gross_margin),
        roe: value(row.roe), debt_ratio: value(row.debt_ratio) });
    }
    const source = data?.source || (/^\d{6}$/.test(symbol) ? "新浪财经" : "yfinance");
    if (rows.length < 5) warnings.push("只取得 " + rows.length + " 期年报");
    return { status: 200, value: { periods, source, currency, warnings } };
  }
  if (view === "valuation") {
    if (/\.(T|KS|KQ|TW|TWO)$/.test(symbol)) {
      return { status: 400, value: { error: "估值分位仅支持 A 股、港股和美股" } };
    }
    const data = await read("get_valuation_history", { years: 5 }, "估值历史");
    if (!data?.metrics) return { status: 502, value: { error: warnings.join(" · ") || "估值历史暂不可用" } };
    const shareBasis = data.share_basis === "cover_shares_outstanding" || data.share_basis === "weighted_diluted_shares"
      ? data.share_basis : undefined;
    return { status: 200, value: { metrics: data.metrics, source: data.source, sampling: data.sampling, shareBasis, warnings } };
  }
  if (view === "calendar") {
    const events: CalendarEvent[] = [];
    const reportPeriods = /^\d{6}$/.test(symbol) ? reportDates() : [""];
    if (/\.(KS|KQ|TW|TWO)$/.test(symbol)) {
      warnings.push("当前市场不支持财报日历");
      reportPeriods.length = 0;
    }
    const [dividends, ...reports] = await Promise.all([
      read("get_dividends", { mode: "calendar" }, "分红日历"),
      ...reportPeriods.map(report_date => read("get_earnings_calendar", { report_date }, report_date + "财报日历")),
    ]);
    reports.forEach((report, i) => {
      const source = report?.source || "来源未知";
      for (const row of report?.disclosures ?? []) {
        const date = row.actual_date || row.scheduled_date;
        if (!date) continue;
        const board = row.confirmation === "official_board_meeting_notice";
        const name = board ? "业绩董事会" : "财报披露";
        const status = row.actual_date ? "已披露" : board ? "已公告会议" : row.confirmation === "provider_only" ? "预计 · 待核实" : "预约";
        const period = row.report_date || reportPeriods[i];
        events.push({ date, name: period ? name + "（报告期 " + period + "）" : name, status, source });
      }
    });
    const today = dividends?.as_of ?? "";
    for (const row of dividends?.upcoming ?? dividends?.calendar ?? []) {
      const source = dividends?.source || "来源未知";
      const status = row.status || (row.announcement_date ? "已公告" : "预计 · 待核实");
      if (row.ex_date && row.ex_date >= today) events.push({ date: row.ex_date, name: "除权除息", status, source });
      if (row.payment_date && row.payment_date >= today) events.push({ date: row.payment_date, name: "派息日", status, source });
    }
    events.sort((a, b) => a.date.localeCompare(b.date));
    if (dividends || reports.some(Boolean)) {
      return { status: 200, value: { events, reportPeriods: reportPeriods.filter(Boolean), warnings, asOf: dividends?.as_of } };
    }
    return { status: 502, value: { error: warnings.join(" · ") } };
  }
  return { status: 400, value: { error: "不支持的财务视图" } };
}
