import { chartTools, inspectSeries, table, legendButton } from "./charts.js";
import { el, svgEl } from "./dom.js";
import { fixed } from "./format.js";
import { api } from "./io.js";
import { MAX_PARALLEL_RESEARCH } from "./types.js";
import type { Notice } from "../fundamentals.js";

type Value = number | null | undefined;
type Row = Record<string, Value | string> & {
  period_end: string;
  currency: string;
  revenue_basis?: string;
  revenue_scope?: string;
  gross_margin_basis?: string;
};
interface Report {
  symbol: string;
  class_share?: boolean;
  sector?: string;
  warning?: string;
  periods: Row[];
  snapshot: {
    trailingPE?: number;
    forwardPE?: number;
    priceToBook?: number;
    currentPrice?: number;
    currency?: string;
    marketCap?: number;
    regularMarketTime?: number;
  };
}

const note = (text: string) => el("p", "fin-note", text);
const warn = (text: string) => el("p", "fin-warning", text);
const fmt = (v: unknown, suffix = "", scale = 1) =>
  typeof v === "number" && Number.isFinite(v) ? fixed(v * scale, 2) + suffix : "—";
const pct = (v: Value) => fmt(v, "%", 100);
function basisRows(rows: Row[]) {
  const fields = [["Yahoo 收入字段", ...rows.map((r) => r.revenue_basis || "—")]];
  if (rows.some((r) => r.revenue_scope)) fields.push(["A 股摘要口径", ...rows.map((r) => r.revenue_scope || "—")]);
  fields.push(["毛利率来源", ...rows.map((r) => r.gross_margin_basis || "—")]);
  return fields;
}
function quoteTime(report: Report) {
  const stamp = report.snapshot.regularMarketTime;
  if (!stamp) return "报价时间未知";
  return new Date(stamp * 1000).toISOString().slice(0, 16).replace("T", " ") + " UTC";
}
const colors = ["var(--accent)", "#cb8325", "#139984", "#a660c2", "#e06485", "#557f97"];

// Queue before fetch so slow research cannot occupy every HTTP connection to the dashboard.
const waiting: (() => void)[] = [];
let active = 0;
async function request<T>(symbol: string, view: string, signal: AbortSignal, params: unknown = {}) {
  if (active === MAX_PARALLEL_RESEARCH) await new Promise<void>(resume => waiting.push(resume));
  else active++;
  try {
    signal.throwIfAborted();
    return await api<T>(
      "./api/research?" + new URLSearchParams({ symbol, view }),
      {
        method: "POST",
        signal,
        headers: { "content-type": "application/json" },
        body: JSON.stringify(params),
      },
      45_000,
    );
  } finally {
    const resume = waiting.shift();
    if (resume) resume();
    else active--;
  }
}

function chart(dates: string[], series: [string, (string | Value)[]][], unit = "") {
  const root = el("div", "research-chart");
  const values = series.flatMap((s) => s[1]).filter((v): v is number => typeof v === "number");
  if (!values.length || dates.length < 2) return note("缺少连续可比样本");
  const lo = Math.min(...values),
    hi = Math.max(...values);
  const svg = svgEl("svg", {
    viewBox: "0 0 680 144",
    width: "100%",
    role: "img",
    "aria-label": series.map((s) => s[0]).join("、"),
  });
  const x = (i: number) => 74 + (i * 584) / (dates.length - 1);
  const y = (v: number) => hi === lo ? 63 : 112 - (98 * (v - lo)) / (hi - lo);
  for (const v of new Set([hi, (hi + lo) / 2, lo])) {
    const text = svgEl("text", { x: 68, y: y(v) + 4, "text-anchor": "end" });
    text.textContent = fmt(v);
    svg.append(text, svgEl("line", { x1: 74, x2: 658, y1: y(v), y2: y(v), stroke: "var(--border)" }));
  }
  const legend = el("div", "chart-legend");
  root.append(legend);
  series.forEach(([label, data], j) => {
    const group = svgEl("g");
    svg.append(group);
    legend.append(legendButton(label, colors[j], group, series.length));
    data.forEach((v, i) => {
      if (typeof v !== "number") return;
      const prev = data[i - 1];
      if (typeof prev === "number")
        group.append(
          svgEl("line", { x1: x(i - 1), y1: y(prev), x2: x(i), y2: y(v), stroke: colors[j], "stroke-width": 2 }),
        );
      const dot = svgEl("circle", { cx: x(i), cy: y(v), r: data.length > 18 ? 1.6 : 3.5, fill: colors[j] });
      const tip = svgEl("title", {});
      tip.textContent = dates[i] + " · " + label + " " + fmt(v);
      dot.append(tip);
      group.append(dot);
    });
  });
  for (const i of dates.keys()) {
    if (dates.length > 6 && i && i !== dates.length - 1) continue;
    const tick = svgEl("text", { x: x(i), y: 136, "text-anchor": i === dates.length - 1 ? "end" : "middle" });
    tick.textContent = dates[i];
    svg.append(tick);
  }
  const readout = el("div", "chart-readout");
  const describe = (i: number) => series.map(([name, values]) => name + " " + fmt(values[i], unit));
  inspectSeries(svg, dates.length, 74, 658, 14, 112, i => {
    readout.textContent = [dates[i], ...describe(i)].join("  ·  ");
  });
  root.append(svg, readout);
  legend.append(chartTools(root, series.map(([label]) => label).join(" / "), () =>
    table(["日期", ...series.map(([label]) => label + unit)], dates.map((date, i) => [date, ...series.map(([, values]) => fmt(values[i]))]))));
  return root;
}

type Metric = [string, string, string?, number?];
const ratios: Metric[] = [
  ["sales_growth", "营收同比", "%"],
  ["profit_growth", "归母净利润同比", "%"],
  ["gross_margin", "毛利率", "%"],
  ["operating_margin", "营业利润率", "%"],
  ["net_margin", "归母净利率", "%"],
  ["roe", "ROE", "%"],
  ["roic", "ROIC", "%"],
  ["cash_conversion", "经营现金流 / 合并净利润", "×"],
  ["fcf_yield", "年报自由现金流 / 市值", "%"],
];

function quality(body: HTMLElement, report: Report) {
  const rows = report.periods,
    latest = rows.at(-1)!;
  const dates = rows.map((r) => r.period_end);
  body.append(
    note("Yahoo 标准化年报 · 金额以百万计 · 日期为来源标注的财期末，披露日未知 · 缺失或不可比显示 —"),
    table(
      ["年报", ...dates],
      [
        ["报表币种", ...rows.map((r) => r.currency)],
        ...basisRows(rows),
      ],
    ),
    note(
      "市值快照 · " +
        quoteTime(report) +
        " · " +
        (report.snapshot.currency || "币种未知") +
        " · 仅在报表币种与交易币种相同时计算最近年度自由现金流收益率。",
    ),
  );
  if (report.sector === "Financial Services")
    body.append(warn("金融企业的现金流、营运资本和偿债分析需结合监管指标，已略去不适用的比率。"));
  else if (typeof latest.cash_conversion === "number" && latest.cash_conversion < 1)
    body.append(warn("最近年度经营现金流低于合并净利润，请结合应收、存货和季节性核对。"));
  if (rows.every((r) => r.currency === latest.currency))
    body.append(
      chart(
        dates,
        [
          ["合并净利润", "consolidated_income"],
          ["经营现金流", "operating_cash_flow"],
          ["自由现金流", "fcf"],
        ].map(([label, key]) => [label, rows.map((r) => (typeof r[key] === "number" ? r[key] / 1e6 : null))]),
        " 百万 " + latest.currency,
      ),
    );
  const amount = (key: string, label: string): Metric => [key, label, "", 1e-6];
  function section(title: string, fields: Metric[]) {
    body.append(
      el("h3", "", title),
      table(
        ["指标", ...dates],
        fields.map(([k, label, suffix, scale]) => [label, ...rows.map((r) => fmt(r[k], suffix, scale))]),
      ),
    );
  }
  section("利润与现金", [
    amount("revenue", "营收"),
    amount("net_income", "归母净利润"),
    amount("consolidated_income", "合并净利润"),
    amount("operating_cash_flow", "经营现金流"),
    amount("capital_expenditure", "资本开支"),
    amount("fcf", "自由现金流"),
    ...ratios,
    ["accruals_to_avg_assets", "应计利润 / 平均资产", "%", 100],
  ]);
  if (report.warning) body.append(warn(report.warning));
  if (rows.some((r) => r.parent_income != null))
    section("A 股归母口径 · AKShare 财务摘要", [
      amount("parent_income", "归母净利润"),
      amount("adjusted_income", "扣非归母净利润"),
      ["adjusted_growth", "扣非同比", "%"],
      ["nonrecurring_share", "非经常性损益 / 正归母利润", "%"],
      ["reported_diluted_eps", "稀释 EPS（元）"],
    ]);
  section("杜邦分解", [
    ["net_margin", "归母净利率", "%"],
    ["asset_turnover", "资产周转率", "×"],
    ["leverage", "权益乘数", "×"],
    ["roe", "ROE", "%"],
  ]);
  section("营运与偿债", [
    ["receivables_growth_minus_revenue_pp", "应收增速 − 营收增速", " pp"],
    ["inventory_growth_minus_revenue_pp", "存货增速 − 营收增速", " pp"],
    ["receivable_days", "应收天数"],
    ["inventory_days", "存货天数"],
    ["payable_days", "应付天数"],
    ["cash_cycle", "现金转换天数"],
    amount("net_debt", "净债务"),
    ["short_cover", "现金 / 短期债务", "×"],
    ["interest_cover", "营业利润 / 利息费用", "×"],
  ]);
  section("回报与稀释", [
    amount("dividends", "现金分红"),
    amount("buybacks", "股份回购"),
    amount("issuance", "发行股份"),
    amount("stock_compensation", "股份支付"),
    ["share_growth", "期末股数变化", "%"],
  ]);
  body.append(
    note(
      "现金流出按来源符号显示，资本开支取绝对值。自由现金流为经营现金流减资本开支。应计利润为合并净利润减经营现金流。ROE 使用平均归母权益。ROIC 使用税后营业利润和平均投入资本（含少数股东的权益加长短债减现金，不含租赁调整）。应付天数以营业成本近似采购额。pp 表示百分点。",
    ),
  );
}

function scatter(reports: Report[]) {
  const root = el("section");
  const points = reports.flatMap((r) => {
    const x = r.periods.at(-1)?.profit_growth,
      y = r.snapshot.trailingPE;
    return typeof x === "number" && typeof y === "number" && y > 0
      ? [{ x, y, label: r.symbol, cap: r.snapshot.marketCap, ccy: r.snapshot.currency }]
      : [];
  });
  if (points.length < 2) return note("散点图需要至少两组正 PE 和可比净利润增速");
  const maxX = Math.max(...points.map((p) => p.x), 0),
    minX = Math.min(...points.map((p) => p.x), 0);
  const maxY = Math.max(...points.map((p) => p.y));
  const size = points.every((p) => p.ccy && p.ccy === points[0].ccy && p.cap && p.cap > 0);
  const maxCap = Math.max(...points.map((p) => p.cap || 0));
  const svg = svgEl("svg", { viewBox: "0 0 680 210", width: "100%" });
  svg.append(svgEl("path", { d: "M44 12V178H652", fill: "none", stroke: "var(--border)" }));
  points.forEach((p, i) => {
    const x = 100 + (480 * (p.x - minX)) / (maxX - minX || 1),
      y = 163 - (110 * p.y) / maxY;
    const label = svgEl("text", { x, y: y - 22, "text-anchor": "middle" });
    label.textContent = p.label + " · " + fmt(p.x, "%") + " / " + fmt(p.y, "×");
    svg.append(
      svgEl("circle", { cx: x, cy: y, r: size ? Math.max(4, 18 * Math.sqrt(p.cap! / maxCap)) : 7, fill: colors[i] }),
      label,
    );
  });
  root.append(
    note(
      "横轴为年报净利润同比，纵轴为 PE-TTM" + (size ? "，圆面积反映同币种市值" : "，不同币种或缺少市值时使用等大圆点"),
    ),
    svg,
  );
  return root;
}

export async function showPeers(symbols: string[]) {
  const dialog = el("dialog", "fin-dialog research-dialog"),
    head = el("div", "fin-head"),
    close = el("button", "", "关闭");
  const body = el("div", "fin-body research-body");
  head.append(el("strong", "", "同行基本面对比"), close);
  const ctrl = new AbortController();
  close.onclick = () => dialog.close();
  dialog.onclose = () => {
    ctrl.abort();
    dialog.remove();
  };
  body.append(note("正在读取年报与估值…"));
  dialog.append(head, body);
  document.body.append(dialog);
  dialog.showModal();
  const all = await Promise.allSettled(symbols.map((s) => request<Report>(s, "quality", ctrl.signal)));
  if (ctrl.signal.aborted) return;
  body.replaceChildren();
  const reports: Report[] = [];
  all.forEach((res, i) =>
    res.status === "fulfilled" ? reports.push(res.value) : body.append(warn(symbols[i] + " · " + res.reason.message)),
  );
  if (reports.length < 2) {
    body.append(note("至少需要两家公司返回财报"));
    return;
  }
  const latest = reports.map((r) => r.periods.at(-1)!);
  const cols = reports.map((r) => r.symbol);
  body.append(
    table(
      ["快照", ...cols],
      [
        ["板块", ...reports.map((r) => r.sector || "—")],
        ["财期末", ...latest.map((r) => r.period_end)],
        ...basisRows(latest),
        ["报表币种", ...latest.map((r) => r.currency)],
        ["报价时点", ...reports.map(quoteTime)],
        ["交易币种", ...reports.map((r) => r.snapshot.currency || "—")],
        ...(["trailingPE", "forwardPE", "priceToBook"] as const).map((k, i) => [
          ["PE-TTM", "Forward PE", "PB"][i],
          ...reports.map((r) => fmt(r.snapshot[k], "×")),
        ]),
      ],
    ),
  );
  if (reports.some((r) => r.class_share))
    body.append(note("分类股份的每股净资产可能对应其他类别，PB 留空。"));
  const companies = reports.map((r, i) => {
    const row = latest[i];
    const unknown = "unknown-" + i;
    const industry = r.sector === "Financial Services" ? "financial" : r.sector ? "nonfinancial" : unknown;
    const revenue = row.revenue_basis ? [row.revenue_basis, row.revenue_scope].join("/") : unknown;
    const quote = r.snapshot.regularMarketTime ? quoteTime(r).slice(0, 10) : unknown;
    const metrics = ratios.map(([name, , unit]) => {
      let basis = "annual";
      if (["sales_growth", "operating_margin", "net_margin"].includes(name)) basis = revenue;
      if (name === "gross_margin") basis = revenue + "/" + (row.gross_margin_basis || unknown);
      if (name === "fcf_yield") basis = quote;
      return { name, unit, basis: industry + "/" + basis, value: row[name] ?? null };
    });
    return { symbol: r.symbol, period: row.period_end, metrics };
  });
  try {
    const result = await request<{ metrics: Record<string, { comparable: boolean }> }>(cols[0], "peers", ctrl.signal, {
      companies,
    });
    body.append(
      table(
        ["年报指标", ...cols],
        ratios.map(([key, label, suffix]) => [
          label + (result.metrics[key]?.comparable ? "" : " *"),
          ...latest.map((r) => fmt(r[key], suffix)),
        ]),
      ),
    );
    body.append(
      note(
        "* 有效样本不足、金融与非金融企业混合，或口径、日期不一致，仅并列展示。同行由你选择，估值为 Yahoo 快照。年报日期为标准化财期末，披露日未知。",
      ),
    );
    if (result.metrics.profit_growth?.comparable) body.append(scatter(reports));
    const select = el("select");
    select.setAttribute("aria-label", "趋势指标");
    for (const [key, label] of ratios) {
      const op = el("option", "", label);
      op.value = key;
      select.append(op);
    }
    const plot = el("div");
    const dates = [...new Set(reports.flatMap((r) => r.periods.map((row) => row.period_end)))].sort();
    const draw = () =>
      plot.replaceChildren(
        chart(
          dates,
          reports.map((r) => [
            r.symbol,
            dates.map((d) => r.periods.find((row) => row.period_end === d)?.[select.value]),
          ]),
        ),
      );
    select.value = "roe";
    select.onchange = draw;
    draw();
    body.append(el("h3", "", "历史趋势"), select, plot);
  } catch (e) {
    body.append(warn((e as Error).message));
  }
}

function field(parent: HTMLElement, label: string, value: unknown, type = "number") {
  const wrap = el("label", "", label),
    input = el("input");
  input.type = type;
  if (type === "number") input.step = "any";
  if (value != null) input.value = String(value);
  input.required = true;
  wrap.append(input);
  parent.append(wrap);
  return input;
}

interface Model {
  valuation: { value_per_share: number; terminal_value_pct: Value };
  reverse_dcf: { status: string; growth_rates: number[] };
  sensitivity: { terminal_growth: number; terminal_wacc: number; value_per_share: Value }[];
}

function dcf(body: HTMLElement, report: Report, signal: AbortSignal) {
  if (report.sector === "Financial Services") {
    body.append(warn("金融企业不适用此 FCFF 模型"));
    return;
  }
  const row = report.periods.at(-1)!,
    currency = row.currency;
  const form = el("form", "research-form"),
    results = el("div"),
    button = el("button", "research-primary", "计算估值与隐含增速");
  const amount = (k: string) => (typeof row[k] === "number" ? Number((row[k] / 1e6).toFixed(4)) : null);
  form.append(el("h3", "", "财报与股价"));
  const revenue = field(form, "年营收（百万）", amount("revenue"));
  const cash = field(form, "现金（百万）", amount("cash"));
  const debt = field(form, "债务（百万）", amount("total_debt"));
  const minority = field(form, "少数权益（百万）", amount("minority_interest"));
  const shares = field(form, "稀释股数（百万股）", report.class_share ? null : amount("diluted_shares"));
  if (report.class_share) form.append(warn("请将各类别股份按每股权益折算成当前类别，再填写稀释总股数。"));
  const price = field(
    form,
    "每股价格（" + currency + "）",
    currency === report.snapshot.currency ? report.snapshot.currentPrice : null,
  );
  form.append(el("h3", "", "经营预测"));
  const years = field(form, "预测期（年）", 5);
  years.min = "1";
  years.max = "10";
  years.step = "1";
  const growth = field(form, "营收增速 %", 10);
  const margin = field(
    form,
    "营业利润率 %",
    typeof row.operating_margin === "number" ? row.operating_margin.toFixed(2) : null,
  );
  const tax = field(form, "有效税率 %", typeof row.tax_rate === "number" ? (100 * row.tax_rate).toFixed(2) : null);
  const wacc = field(form, "折现率 WACC %", 10);
  const capital = field(form, "销售额 / 投入资本", 2);
  form.append(el("h3", "", "终值假设"));
  const terminal = field(form, "永续增速 %", 2);
  const roic = field(form, "终值 ROIC %", 12);
  const terminalWacc = field(form, "终值 WACC %", 9);
  body.append(
    note(
      row.period_end +
        " · Yahoo 标准化年报（披露日未知） · " +
        ([row.revenue_basis, row.revenue_scope].filter(Boolean).join(" · ") || "收入缺失") +
        " · " +
        currency +
        " · 报价 " +
        quoteTime(report) +
        " · " +
        (report.snapshot.currency || "币种未知") +
        " · 同币种时预填日缓存价格，请核实币种、股本和债务，空项需要手动填写。",
    ),
    note(
      "期末股数 " +
        fmt(amount("shares_outstanding"), " 百万股") +
        "，与稀释股数不同。最近营收同比 " +
        fmt(row.sales_growth, "%") +
        "。预测参数为可编辑示例，利润率及税率优先取年报。",
    ),
    form,
    results,
  );
  if (currency !== report.snapshot.currency)
    form.before(warn("交易币种与报表币种不同，请先自行换算每股价格至 " + currency));
  if (report.warning) form.before(warn(report.warning));
  if (!report.sector) form.before(warn("行业未知，请先确认企业适用非金融企业 FCFF 模型。"));
  if (row.total_debt == null) form.before(warn("长短期债务数据不全，请根据年报核实债务合计。"));
  form.append(button);
  let version = 0;
  form.oninput = () => {
    version++;
    results.replaceChildren();
  };
  form.onsubmit = async (e) => {
    e.preventDefault();
    const id = ++version;
    const annual = (v: number) => Array(years.valueAsNumber).fill(v / 100);
    const params = {
      currency,
      units: "million",
      reverse: true,
      current_price: price.valueAsNumber,
      diluted_shares: shares.valueAsNumber,
      base_revenue: revenue.valueAsNumber,
      cash: cash.valueAsNumber,
      debt: debt.valueAsNumber,
      minority_interests: minority.valueAsNumber,
      sales_to_capital: capital.valueAsNumber,
      operating_margin: annual(margin.valueAsNumber),
      tax_rate: annual(tax.valueAsNumber),
      wacc: annual(wacc.valueAsNumber),
      terminal_wacc: terminalWacc.valueAsNumber / 100,
      terminal_growth: terminal.valueAsNumber / 100,
      terminal_roic: roic.valueAsNumber / 100,
    };
    results.replaceChildren(note("正在计算…"));
    button.disabled = true;
    try {
      const scenarios = await Promise.all(
        [-3, 0, 3].map((shift) => {
          const rate = growth.valueAsNumber + shift;
          if (shift && (rate < -99 || rate > 1000)) return null;
          return request<Model>(report.symbol, "dcf", signal, {
            ...params,
            reverse: shift === 0,
            revenue_growth: annual(rate),
          });
        }),
      );
      if (id !== version) return;
      const model = scenarios[1]!,
        grid = model.sensitivity;
      const reverse = model.reverse_dcf;
      const implied =
        reverse.status === "indeterminate" ? "无法唯一确定" : reverse.growth_rates.map(pct).join(" / ") || "范围内无解";
      results.replaceChildren(
        el("h3", "", "现价隐含年营收增速  " + implied),
        note("其余假设不变，求解预测期内恒定增速。终值现值占企业价值 " + fmt(model.valuation.terminal_value_pct, "%")),
        table(
          ["营收增长情景", "增速 −3 pp", "基准", "增速 +3 pp"],
          [["每股估值 · " + currency, ...scenarios.map((m) => fmt(m?.valuation.value_per_share))]],
        ),
        el("h3", "", "每股估值敏感性"),
        table(
          ["终值 WACC / 永续增速", ...grid.slice(0, 3).map((v) => pct(v.terminal_growth))],
          [0, 3, 6].map((i) => [
            pct(grid[i].terminal_wacc),
            ...grid.slice(i, i + 3).map((v) => fmt(v.value_per_share)),
          ]),
        ),
      );
      results.scrollIntoView({ block: "nearest" });
    } catch (e) {
      if (id === version) results.replaceChildren(warn((e as Error).message));
    } finally {
      button.disabled = false;
    }
  };
}

interface Bridge {
  price_return: number;
  eps_contribution: Value;
  multiple_contribution: Value;
}
interface Estimate {
  period: string;
  mean: number;
  currency?: string;
  basis?: string;
  count?: number;
  as_of?: string;
  source: string;
}
interface Expectations {
  estimates: Estimate[];
  attribution?: string;
  warnings?: string[];
  fetched_at?: string;
  quote_currency?: string;
  changes: (Bridge & {
    period: string;
    days: number;
    previous_date: string | null;
    current_date: string | null;
    old: number;
    new: number;
  })[];
}
interface Valuation extends Bridge {
  source: string;
  price_through: string;
  sampling?: string;
  share_basis?: string;
  combined_classes?: boolean;
  series: { date: string; close: number; pe: Value; eps: Value }[];
}
function estimateNotes(parent: HTMLElement, data: Expectations) {
  if (data.fetched_at) parent.append(note("查询时间 " + new Date(data.fetched_at).toLocaleString() + " · 本地时区"));
  if (data.attribution) parent.append(note(data.attribution));
  for (const warning of data.warnings || []) parent.append(warn(warning));
}

function attribution(body: HTMLElement, symbol: string, signal: AbortSignal) {
  const actual = el("section"),
    forward = el("section");
  actual.append(note("正在对齐历史收盘价和 PE…"));
  forward.append(note("正在查询分析师预期…"));
  body.append(actual, forward);
  request<Valuation>(symbol, "valuation", signal)
    .then((v) => {
      const dates = v.series.map((r) => r.date);
      actual.replaceChildren(
        el("h3", "", "区间股价变化  " + pct(v.price_return)),
        note(
          dates[0] +
            " 至 " +
            dates.at(-1) +
            " · Yahoo 收盘价与 " +
            v.source +
            " PE-TTM · 仅正 PE 可推算隐含 EPS。该数值按交易币种计，可能包含汇率变化。",
        ),
      );
      if (v.price_through > dates.at(-1)!)
        actual.append(note("价格更新至 " + v.price_through + "，估值仅对齐至 " + dates.at(-1)));
      if (v.sampling === "weekly") {
        const basis = v.share_basis === "weighted_diluted_shares" ? "加权平均稀释股数" : "封面披露的在外股数";
        actual.append(note("按每周最后一个已收盘交易日取样，股本取 SEC 申报文件的" + basis + "。"));
      }
      if (v.combined_classes) {
        actual.append(
          warn("无法确认不同类别股份的折算比例，仅列股价变化，不推算 PE、隐含 EPS 或贡献。"),
          chart(dates, [["收盘价", v.series.map((r) => r.close)]]),
        );
        return;
      }
      if (v.eps_contribution == null) actual.append(warn("起点或终点缺少正 PE，保留实际区间，不拆分贡献。"));
      else
        for (const [label, value] of [
          ["盈利贡献", v.eps_contribution],
          ["估值贡献", v.multiple_contribution],
        ] as const) {
          const bar = el("div", "research-bar", label + "  " + fmt(value, " pp", 100));
          const fill = el("i");
          fill.style.width = Math.min(100, Math.abs(value ?? 0) * 100) + "%";
          fill.style.background = (value ?? 0) < 0 ? "var(--down)" : "var(--up)";
          bar.append(fill);
          actual.append(bar);
        }
      actual.append(note("优先计算隐含 EPS 贡献，剩余价格变化计入估值贡献。不含分红，跨源股本口径差异可能影响结果。"));
      const trends = el("div", "attribution-trends");
      actual.append(trends);
      for (const [k, label] of [
        ["close", "收盘价"],
        ["pe", "PE-TTM"],
        ["eps", "隐含 EPS"],
      ] as const)
        trends.append(chart(dates, [[label, v.series.map((r) => r[k])]]));
    })
    .catch((error: Error) => actual.replaceChildren(warn(error.message)));
  request<Expectations>(symbol, "expectations", signal)
    .then((data) => {
      forward.replaceChildren(el("h3", "", "分析师 EPS 预期"));
      estimateNotes(forward, data);
      if (!data.estimates.length) {
        forward.append(note("暂无可用预期"));
        return;
      }
      forward.append(
        table(
          ["来源", "目标期", "均值", "币种", "样本", "口径", "数据日期"],
          data.estimates.map((r) => [
            r.source,
            r.period,
            fmt(r.mean),
            r.currency || "—",
            String(r.count ?? "—"),
            r.basis || "—",
            r.as_of || "—",
          ]),
        ),
      );
      if (data.changes.length)
        forward.append(
          note(
            "Yahoo 预期趋势 · 0q / +1q 为本季 / 下季，0y / +1y 为本财年 / 下财年。相对期和分析师样本可能变化。股价（" +
              (data.quote_currency || "币种未知") +
              "）取目标日及前 7 天内最近收盘价。非正 EPS 不拆分贡献。",
          ),
          table(
            ["目标期", "回看", "收盘日期", "EPS 变化", "股价", "盈利贡献", "估值贡献"],
            data.changes.map((c) => [
              c.period,
              c.days + " 天",
              (c.previous_date || "—") + " → " + (c.current_date || "—"),
              fmt(c.old) + " → " + fmt(c.new),
              pct(c.price_return),
              fmt(c.eps_contribution, " pp", 100),
              fmt(c.multiple_contribution, " pp", 100),
            ]),
          ),
        );
    })
    .catch(() => forward.replaceChildren(warn("分析师预期暂不可用")));
}

interface EventResult {
  retrospective: boolean;
  comparison_warning?: string;
  price_basis: string;
  benchmark: string;
  events: {
    event_date: string;
    input_index?: number;
    label?: string;
    effective_date: string | null;
    overlaps_other_event: boolean;
    surprise_pct?: number;
    windows: { horizon: number; return_pct: Value; benchmark_return_pct: Value; excess_return_pct: Value }[];
  }[];
  pead_summary: {
    by_surprise_bucket: Record<
      string,
      { horizons: Record<string, { samples: number; mean_excess_return_pct: Value }> }
    >;
  };
}

function eventPanel(
  body: HTMLElement,
  symbol: string,
  signal: AbortSignal,
  events: Map<string, Record<string, unknown>>,
  notice?: Notice,
) {
  const form = el("form", "research-form"),
    result = el("div"),
    options = el("div"),
    rows = el("div");
  const date = field(form, "披露日期", notice?.date, "date");
  const session = field(form, "生效交易日（可选）", notice?.sessionDate, "date");
  session.required = false;
  const inputKey = () => date.value + "/" + session.value;
  const lookup = el("button", "lookup", "查询公告前预期");
  lookup.type = "button";
  form.append(lookup);
  const info = el("details"),
    fields = el("div", "research-form");
  info.append(el("summary", "", "补充预期差 · 同财期、同币种、同 EPS 口径"), options, fields);
  const kindLabel = el("label", "", "财期类型");
  const kind = el("select");
  kind.required = true;
  const kinds: Record<string, string> = { "": "请选择", annual: "年报", quarter: "单季", ytd: "年内累计", ttm: "TTM" };
  for (const [value, label] of Object.entries(kinds)) {
    const option = el("option", "", label);
    option.value = value;
    kind.append(option);
  }
  kindLabel.append(kind);
  fields.append(kindLabel);
  const period = field(fields, "目标期", null, "text"),
    currency = field(fields, "币种", null, "text"),
    basis = field(fields, "EPS 口径", null, "text");
  const asof = field(fields, "预期日期", null, "date"),
    source = field(fields, "预期来源", null, "text"),
    estimate = field(fields, "预期 EPS", null),
    actual = field(fields, "实际 EPS", null);
  const add = el("button", "research-primary", "加入事件并计算");
  add.type = "submit";
  form.append(info, add);

  let calculation: AbortController | undefined;
  function renderEntries() {
    rows.replaceChildren();
    for (const [key, entry] of events) {
      const suffix = entry.session && entry.session !== entry.date ? " → " + entry.session : "";
      const remove = el("button", "", String(entry.date) + suffix + " ×");
      remove.title = "移除此事件";
      remove.onclick = () => {
        events.delete(key);
        void calculate();
      };
      rows.append(remove);
    }
  }
  async function calculate(retrospective = false) {
    calculation?.abort();
    renderEntries();
    result.replaceChildren();
    if (!retrospective && !events.size) return;
    calculation = new AbortController();
    const current = AbortSignal.any([signal, calculation.signal]);
    const inputs = Array.from(events.entries());
    result.append(note("正在对齐股票与基准交易日…"));
    try {
      const out = await request<EventResult>(
        symbol,
        retrospective ? "earnings" : "events",
        current,
        retrospective ? {} : { events: inputs.map(([, entry]) => entry) },
      );
      if (current.aborted || !body.contains(form)) return;
      if (!out.retrospective) {
        const kept = new Set(out.events.map((event) => event.input_index));
        inputs.forEach(([key], index) => {
          if (!kept.has(index)) events.delete(key);
        });
        renderEntries();
      }
      result.replaceChildren(
        note(
          out.price_basis +
            " · 基准 " +
            out.benchmark +
            " · T 按个股有报价的交易日计。负窗口截至事件前收盘，非负窗口自事件前收盘起算。停牌或缺日可延长窗口，重叠样本不独立。",
        ),
      );
      if (out.retrospective)
        result.prepend(
          warn(
            "Yahoo 历史财报回看 · 预测值没有独立存档日期，财期与 EPS 口径未逐期核实，分组仅供回顾。时间按来源时区显示，EPS 显示值可能已取整，预期差优先采用来源百分比。",
          ),
        );
      if (out.comparison_warning) result.append(warn(out.comparison_warning));
      const buckets = out.pead_summary.by_surprise_bucket;
      if (Object.keys(buckets).length)
        result.append(
          table(
            ["分组平均超额 / 样本数", "T+1", "T+5", "T+20"],
            Object.entries(buckets).map(([k, b]) => [
              ({ beat: "超预期", miss: "低于预期", inline: "符合预期" } as Record<string, string>)[k],
              ...[1, 5, 20].map((h) => fmt(b.horizons[h].mean_excess_return_pct, "%") + " / " + b.horizons[h].samples),
            ]),
          ),
        );
      for (const e of out.events) {
        const record = e.input_index == null ? undefined : inputs[e.input_index][1];
        result.append(
          el(
            "h3",
            "",
            "披露 " +
              e.event_date +
              " · 生效 " +
              (e.effective_date || "尚无交易日") +
              (e.overlaps_other_event ? " · 窗口重叠" : ""),
          ),
        );
        if (e.label) result.append(note(e.label + " · 预期差 " + fmt(e.surprise_pct, "%")));
        if (record?.estimate != null)
          result.append(
            note(
              [
                kinds[String(record.period_type)],
                record.period,
                record.basis,
                record.currency,
                record.source,
                record.as_of,
                "EPS " + record.estimate + " → " + record.actual,
                "预期差 " + fmt(e.surprise_pct, "%"),
              ].join(" · "),
            ),
          );
        result.append(
          table(
            ["窗口", "个股", "基准", "超额"],
            e.windows.map((w) => [
              "T" + (w.horizon > 0 ? "+" : "") + w.horizon,
              fmt(w.return_pct, "%"),
              fmt(w.benchmark_return_pct, "%"),
              fmt(w.excess_return_pct, "%"),
            ]),
          ),
        );
      }
    } catch (e) {
      if (!current.aborted) result.replaceChildren(warn((e as Error).message));
    }
  }
  date.onchange = () => {
    kind.value = "";
    session.value = "";
    session.required = false;
    options.replaceChildren();
    for (const f of [estimate, actual, period, currency, basis, source, asof]) f.value = "";
  };
  lookup.onclick = async () => {
    if (!date.reportValidity()) return;
    const day = date.value;
    const cutoff = new Date(date.valueAsNumber - 86400000).toISOString().slice(0, 10);
    options.replaceChildren(note("正在查找 " + cutoff + " 前可用的预测…"));
    info.open = true;
    try {
      const data = await request<Expectations>(symbol, "expectations", signal, { cutoff });
      if (date.value !== day) return;
      options.replaceChildren(note("请选择与公告一致的财期，并核实预期与实际 EPS 的口径。Tushare 为研报重建均值。"));
      estimateNotes(options, data);
      const choices = data.estimates.filter((r) => r.as_of && r.as_of < day);
      if (!choices.length) options.append(warn("未取得带日期的历史预期。可手填已核实的数据，或仅计算事件收益。"));
      for (const r of choices) {
        const pick = el(
          "button",
          "",
          [r.source, r.period, r.mean, r.currency, r.basis || "口径待核", r.as_of].join(" · "),
        );
        pick.type = "button";
        pick.onclick = () => {
          period.value = r.period;
          kind.value = /^FY\d{4}$/.test(r.period) ? "annual" : "";
          currency.value = r.currency || "";
          asof.value = r.as_of!;
          estimate.value = String(r.mean);
          actual.value = "";
          basis.value = r.basis || "";
          source.value = r.source;
        };
        options.append(pick);
      }
    } catch {
      if (date.value === day) options.replaceChildren(warn("历史预期不可用，可手填。"));
    }
  };
  form.noValidate = true;
  form.onsubmit = (e) => {
    e.preventDefault();
    if (!date.reportValidity() || !session.reportValidity()) return;
    const entry: Record<string, unknown> = { date: date.value, session: session.value };
    if (session.value && session.value < date.value) {
      result.replaceChildren(warn("生效日不能早于披露日"));
      return;
    }
    if (estimate.value || actual.value) {
      info.open = true;
      if (![kind, period, currency, basis, source, asof, estimate, actual].every((f) => f.reportValidity())) return;
      if (asof.value >= date.value) {
        result.replaceChildren(warn("预期日期必须早于披露日期"));
        return;
      }
      Object.assign(entry, {
        as_of: asof.value,
        period_type: kind.value,
        period: period.value,
        currency: currency.value,
        basis: basis.value,
        source: source.value,
        estimate: estimate.valueAsNumber,
        actual: actual.valueAsNumber,
      });
    }
    events.delete(inputKey());
    events.set(inputKey(), entry);
    void calculate();
  };
  const past = el("button", "chart-action", "回看历次财报与超额收益");
  past.onclick = () => void calculate(true);
  const header = el("div", "chart-legend");
  header.append(el("strong", "", "选择公告与生效日期"), past);
  body.append(
    header,
    note(
      "可从公告 K 线选取，也可录入近两年事件。盘后公告请填下一交易日，留空按当日或其后首个交易日计算。同一生效日期再次提交将更新结果。",
    ),
    form,
    rows,
    result,
  );
  if (notice) {
    body.prepend(el("strong", "", notice.title));
    if (events.has(inputKey())) void calculate();
    else if (!notice.time || notice.sessionDate) form.requestSubmit();
    else {
      session.required = true;
      body.prepend(warn("无法自动核对交易日，请填写生效交易日。"));
    }
  }
}

export function appendResearch(symbol: string, tabs: HTMLElement, body: HTMLElement, signal: AbortSignal) {
  let pending: Promise<Report> | undefined;
  const events = new Map<string, Record<string, unknown>>();
  let eventController: AbortController | undefined;
  let selected: Notice | undefined;
  let eventTab: HTMLButtonElement;
  for (const [view, label] of [
    ["quality", "财务质量"],
    ["attribution", "盈利归因"],
    ["dcf", "反向 DCF"],
    ["events", "事件研究"],
  ]) {
    const tab = el("button", "", label),
      panel = el("div", "research-body");
    if (view === "events") eventTab = tab;
    panel.hidden = true;
    tab.onclick = async () => {
      for (const b of tabs.children) b.setAttribute("aria-pressed", String(b === tab));
      for (const child of body.children) (child as HTMLElement).hidden = child !== panel;
      body.scrollTop = 0;
      if (typeof window !== "undefined") window.scrollTo?.(0, 0);
      if (panel.childElementCount && !selected) return;
      panel.replaceChildren();
      if (view === "events") {
        eventController?.abort();
        eventController = new AbortController();
        eventPanel(panel, symbol, AbortSignal.any([signal, eventController.signal]), events, selected);
        selected = undefined;
        return;
      }
      if (view === "attribution") {
        attribution(panel, symbol, signal);
        return;
      }
      panel.append(note("正在读取三大报表…"));
      try {
        const report = await (pending ??= request<Report>(symbol, "quality", signal));
        panel.replaceChildren();
        if (view === "quality") quality(panel, report);
        else dcf(panel, report, signal);
      } catch (e) {
        pending = undefined;
        const retry = el("button", "", "重试");
        retry.onclick = () => {
          panel.replaceChildren();
          tab.click();
        };
        panel.replaceChildren(warn((e as Error).message), retry);
      }
    };
    tabs.append(tab);
    body.append(panel);
  }
  return (notice: Notice) => {
    selected = notice;
    eventTab.click();
  };
}
