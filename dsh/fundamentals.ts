import { callTool } from "../scripts/tool-calls.mjs";
import type { RunPy } from "./dashboard.js";
import { fundamentalSymbol } from "./web/types.js";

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

export interface Candle { date: string; open: number; high: number; low: number; close: number }
export interface Notice { date: string; title: string; time?: string; sessionDate?: string; barDate: string | null; url: string | null }

interface ProviderData {
  sectors?: Array<{ name: string; board_type: string; source: string }>;
  industry?: string;
  sector?: string;
  announcements?: Array<{ title: string; date: string; session_date?: string; published_at?: string; acceptance_datetime?: string;
    pdf_url?: string; document_url?: string; filing_url?: string }>;
  truncated?: boolean;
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

export interface IncomeFlowOpex {
  key: string;
  label: string;
  amount: number;
  pct: number | null;
  yoy: number | null;
}

export interface IncomeFlowSegment {
  name: string;
  amount: number;
  pct: number | null;
  yoy?: number | null;
  children?: IncomeFlowSegment[];
}

export interface IncomeFlowPeriod {
  date: string;
  label: string;
  revenue: number | null;
  revenue_yoy: number | null;
  cost_of_revenue: number | null;
  cost_pct: number | null;
  cost_yoy?: number | null;
  gross_profit: number | null;
  gross_margin: number | null;
  gross_yoy: number | null;
  opex_items: IncomeFlowOpex[];
  operating_expense: number | null;
  operating_expense_yoy?: number | null;
  operating_income: number | null;
  operating_margin: number | null;
  operating_yoy: number | null;
  tax: number | null;
  tax_pct: number | null;
  tax_yoy?: number | null;
  interest: number | null;
  interest_pct: number | null;
  interest_yoy?: number | null;
  other_net: number | null;
  other_net_yoy?: number | null;
  net_income: number | null;
  net_margin: number | null;
  net_income_yoy: number | null;
  is_financial_like: boolean;
  segments: IncomeFlowSegment[];
  segments_note: string | null;
  segments_exact?: boolean;
  can_sankey: boolean;
  non_sankey_reason: string | null;
}

export interface IncomeFlowData {
  symbol: string;
  freq: "quarterly" | "annual";
  currency: string | null;
  source: string;
  warnings: string[];
  periods: IncomeFlowPeriod[];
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

export function cleanWarnings(value: unknown): string[] {
  if (!Array.isArray(value)) return [];
  return value
    .filter((w): w is string => typeof w === "string")
    .map(w => w.replace(/[\r\n]+/g, " ").trim())
    .filter(w => w.length > 0 && w.length <= 120 && !/(?:https?:\/\/|Traceback|[A-Za-z]:\\|\/Users\/|\/home\/)/i.test(w))
    .slice(0, 6);
}

export async function loadFundamentals(
  code: string,
  view: string | null,
  run: RunPy,
  options?: { freq?: string | null },
) {
  const symbol = fundamentalSymbol(code);
  if (!symbol) {
    return { status: 400, value: { error: "该标的不支持个股财务分析" } };
  }
  const warnings: string[] = [];
  async function read(tool: string, params: Record<string, unknown>, label: string): Promise<ProviderData | null> {
    try {
      const data = JSON.parse(await callTool(tool, { symbol, ...params }, run));
      if (typeof data?.error === "string" && data.error.startsWith("Set SEC_USER_AGENT")) {
        warnings.push(label + "需要配置 SEC_USER_AGENT");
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

  if (view === "sector") {
    const domestic = /^\d{6}$/.test(symbol);
    const info = await read(domestic ? "resolve_stock_sectors" : "get_stock_info", {}, "行业");
    const board = info?.sectors?.find(b => b.board_type === "industry")
      ?? info?.sectors?.find(b => b.board_type === "concept");
    const name = domestic ? board?.name : info?.sector || info?.industry;
    if (!name) return { status: 502, value: { error: "缺少板块信息" } };
    return { status: 200, value: { name, kind: board?.board_type === "concept" ? "概念" : "行业", source: board?.source || "yfinance" } };
  }

  if (view === "notices") {
    if (/\.(T|KS|KQ|TW|TWO)$/.test(symbol)) return { status: 400, value: { error: "公告仅支持 A 股、港股和美股" } };
    const [raw, data] = await Promise.all([
      callTool("get_kline", { symbol, count: 60 }, run).then(JSON.parse).catch(() => null),
      read("get_announcements", { top: 200 }, "公告"),
    ]);
    if (!Array.isArray(data?.announcements)) {
      return { status: 502, value: { error: warnings.join(" · ") || "公告数据不可用" } };
    }
    const bars: Candle[] = Array.isArray(raw) && raw.every(row => row && typeof row === "object")
      ? raw.map(({ date, open, high, low, close }) => ({ date, open, high, low, close }))
        .sort((a, b) => String(a.date).localeCompare(String(b.date))) : [];
    if (!bars.length || bars.some((b, i) => !/^\d{4}-\d{2}-\d{2}$/.test(b.date) || b.date === bars[i-1]?.date ||
      ![b.open,b.high,b.low,b.close].every(Number.isFinite) || b.low > Math.min(b.open,b.close) || b.high < Math.max(b.open,b.close))) {
      bars.length = 0;
      warnings.push("日 K 不可用或数据不完整，仅显示公告列表");
    }
    if (data.truncated) warnings.push("公告列表已截断，部分事件可能未显示");
    if (data.announcements.some(row => (row.published_at || row.acceptance_datetime) && !row.session_date)) {
      warnings.push("部分公告的披露时刻无法与交易日历对齐，仅列出原文");
    }
    const notices = data.announcements.map(row => {
      const time = row.published_at || row.acceptance_datetime;
      // A verified session must match exactly, even when the price feed skips a day.
      const bar = row.session_date ? bars.find(b => b.date === row.session_date)
        : !time && bars.length && row.date >= bars[0].date ? bars.find(b => b.date >= row.date) : undefined;
      const url = row.pdf_url || row.document_url || row.filing_url || "";
      return {
        date: row.date, title: row.title, time,
        sessionDate: row.session_date, barDate: bar?.date ?? null,
        url: /^https:\/\/(?:www\.sec\.gov|static\.cninfo\.com\.cn|www1\.hkexnews\.hk)\//i.test(url) ? url : null,
      };
    });
    return { status: 200, value: { warnings, bars, notices, source: data.source, priceSource: bars.length ? raw[0].source : undefined, adjusted: bars.length ? raw[0].adjusted : undefined } };
  }

  if (view === "sankey") {
    const freq = options?.freq === "annual" ? "annual" : "quarterly";
    try {
      const raw = JSON.parse(await run("stock_data.py", ["income_flow", symbol, "--freq", freq, "--periods", "6"]));
      if (raw && typeof raw === "object" && !Array.isArray(raw) && !raw.error && Array.isArray(raw.periods) && raw.periods.length) {
        return {
          status: 200,
          value: {
            symbol: raw.symbol || symbol,
            freq: raw.freq === "annual" ? "annual" : "quarterly",
            currency: raw.currency ?? null,
            source: raw.source || (/^\d{6}$/.test(symbol) ? "东方财富" : "yfinance"),
            warnings: cleanWarnings(raw.warnings),
            periods: raw.periods as IncomeFlowPeriod[],
          },
        };
      }
    } catch { /* Never forward Python errors, provider details or local paths. */ }
    return { status: 502, value: { error: "收支桑基图数据暂不可用" } };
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
