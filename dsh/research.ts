import { withJsonInput } from "../scripts/json-input.mjs";
import { failureMessage } from "../scripts/cli-json.mjs";
import { MAX_COMPARISON, researchSymbol } from "./web/types.js";
import { normalizeSymbol, watchlistLookup } from "./watchlist-store.js";
import { MAX_BODY, HttpError, parseJson, INTERACTIVE, type DashboardJobs } from "./dashboard-jobs.js";
import type { createSnapshot } from "./snapshot.js";
import type { RunPy } from "./dashboard.js";

// The shared Python commands also support other operations, such as SOTP and listing premiums.
const DCF_FIELDS = new Set([
  "currency", "units", "reverse", "current_price", "diluted_shares", "base_revenue",
  "cash", "debt", "minority_interests", "sales_to_capital", "revenue_growth", "operating_margin",
  "tax_rate", "wacc", "terminal_wacc", "terminal_growth", "terminal_roic",
]);

export function createResearch(runPy: RunPy, cachedWatchlist: () => string[], market: ReturnType<typeof createSnapshot>, jobs: DashboardJobs) {
  const { limiter, interactive, research, comparisonFiles, researchFiles } = jobs;
  const { rejectKnownFund, needsListingCheck } = market;
  function searchListings(query: string, queue: typeof limiter, timeout: number, signal: AbortSignal) {
    return interactive(queue, signal, () => runPy("name_resolver.py", ["resolve", query, "--top", "8"], timeout, signal))
      .then(parseJson);
  }

  async function checkListing(symbol: string, queue: typeof limiter, signal: AbortSignal) {
    // The resolver already excludes open-end funds. Only an exact stock code is evidence.
    const matches = await searchListings(symbol, queue, 5_000, signal).catch(() => null);
    signal.throwIfAborted();
    // A quote or a fund classification may have arrived while the lookup was running.
    if (!needsListingCheck(symbol)) return;
    if (!Array.isArray(matches) || !matches.some(item => item?.code === symbol)) {
      throw new HttpError(409, "尚未确认标的类型，请核对股票代码或稍后重试");
    }
    // Reuse positive evidence across tabs. Removing the quote slot drops the match too.
    market.markListed(symbol);
  }

  function runAnalysis(command: "comparison" | "dcf" | "peers" | "desktop", input: object, signal: AbortSignal, stocks: string[] = []) {
    const queue = command === "comparison" ? limiter : research;
    const files = command === "comparison" ? comparisonFiles : researchFiles;
    const timeout = command === "comparison" ? 10_000 : 41_000;
    const execute = (path: string) => queue.run(INTERACTIVE, async () => {
      stocks.forEach(rejectKnownFund);
      return runPy("stateless_analysis.py", [command, "--input", path], timeout, signal);
    }, signal);
    return interactive(files, signal, () => withJsonInput(input, execute, signal));
  }

  async function analyze(query: URLSearchParams, readBody: (signal: AbortSignal) => Promise<string>, signal: AbortSignal) {
    const reply = (status: number, value: unknown) => ({ status, value });
    const symbol = normalizeSymbol(query.get("symbol"));
    const saved = watchlistLookup(cachedWatchlist())(symbol);
    if (!saved) return reply(404, { error: "请先加入自选" });
    const code = researchSymbol(saved);
    if (!code) {
      return reply(400, { error: "仅支持 A 股、港股和美股个股，请核对代码和交易所前缀" });
    }
    const view = query.get("view") || "";
    if (!["quality", "valuation", "expectations", "events", "earnings", "dcf", "peers"].includes(view)) {
      return reply(400, { error: "不支持的研究视图" });
    }
    const text = await readBody(signal);
    signal.throwIfAborted();
    if (Buffer.byteLength(text) > MAX_BODY) return reply(413, { error: "研究输入过长" });
    let params: Record<string, unknown>;
    try { params = JSON.parse(text || "{}"); }
    catch { return reply(400, { error: "JSON 请求格式不正确" }); }
    if (!params || typeof params !== "object" || Array.isArray(params)) return reply(400, { error: "无效参数" });
    const command = view === "dcf" || view === "peers" ? view : "desktop";
    if (view === "dcf" && Object.keys(params).some(key => !DCF_FIELDS.has(key))) {
      return reply(400, { error: "反向 DCF 仅支持桌面估值表单中的参数" });
    }
    let selected = [saved];
    if (view === "peers") {
      if (Object.keys(params).some(key => key !== "companies")) {
        return reply(400, { error: "基本面对比仅支持自选公司列表" });
      }
      const companies = params.companies;
      if (!Array.isArray(companies) || companies.length < 2 || companies.length > MAX_COMPARISON) {
        return reply(400, { error: "请选择 2 至 6 家公司" });
      }
      const lookup = watchlistLookup(cachedWatchlist());
      selected = companies.map(item => lookup(item?.symbol) ?? "");
      if (!selected.includes(saved) || selected.some(s => !researchSymbol(s)) || new Set(selected).size !== selected.length) {
        return reply(400, { error: "请选择不同的自选股票" });
      }
    }
    for (const s of selected) if (needsListingCheck(s)) await checkListing(s, research, signal);
    const payload = command === "desktop"
      ? { view, symbol: code, cutoff: params.cutoff, events: params.events }
      : params;
    const raw = await runAnalysis(command, payload, signal, selected);
    signal.throwIfAborted();
    selected.forEach(rejectKnownFund);
    const result = parseJson(raw);
    if (!result || typeof result !== "object" || "error" in result) {
      if (result && typeof result === "object" && "error" in result && result.error === failureMessage({ killed: true })) {
        return reply(504, { error: "查询超时，请稍后重试" });
      }
      if (view === "valuation" && result && typeof result === "object" && "reason" in result && result.reason === "missing_sec_identity") {
        return reply(502, { error: "美股历史估值需要配置 SEC_USER_AGENT" });
      }
      if (command === "desktop") {
        return reply(502, { error: view === "events" ? "请检查事件日期、预期口径和行情覆盖" : "数据源暂不可用或缺少可比数据" });
      }
      return reply(422, { error: view === "peers" ? "请检查同行样本和财务指标" : "请检查参数、折现率和终值假设" });
    }
    // Providers use bare A-share codes. Subsequent DCF and peer actions use the saved spelling.
    return reply(200, view === "quality" ? { ...result, symbol } : result);
  }

  return { analyze, runAnalysis, checkListing, searchListings };
}
