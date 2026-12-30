import { cleanWarnings, loadFundamentals } from "./fundamentals.js";
import { MAX_COMPARISON, hasComparableTrend } from "./web/types.js";
import { createWatchlistStore, watchlistLookup } from "./watchlist-store.js";
import { createSnapshot, REGIONS, symbolRegion, type Region, type SnapshotOptions } from "./snapshot.js";
import { createDashboardJobs, HttpError, parseJson } from "./jobs.js";
import { createResearch } from "./research.js";

export interface DashboardOptions extends SnapshotOptions {
  watchlistFile: string;
}

// These requests stop on disconnect. Leave room within the browser's 45 s / 15 s limits for the response.
export const REQUEST_TIMEOUT_MS: ReadonlyMap<string, number> = new Map([
  ["/api/research", 42_000],
  ["/api/comparison", 14_000],
  ["/api/fundamentals", 14_000],
  ["/api/calendar", 14_000],
]);

type DashboardApi = (
  rest: string, method: string | undefined, query: URLSearchParams,
  readBody: (signal: AbortSignal) => Promise<string>, requestSignal?: AbortSignal,
) => Promise<{ status: number; value: unknown }>;

export function createDashboard(options: DashboardOptions) {
  const { runPy, watchlistFile } = options;
  const abort = new AbortController();
  const store = createWatchlistStore(watchlistFile);
  const cachedWatchlist = store.read;
  const jobs = createDashboardJobs();
  const { limiter, pendingJobs, interactive } = jobs;
  const market = createSnapshot(options, cachedWatchlist, jobs, abort.signal);
  const { snapshot, tick, settle, kick, watchItem, needsListingCheck, rejectKnownFund } = market;
  const { analyze, runAnalysis, checkListing, searchListings } = createResearch(runPy, cachedWatchlist, market, jobs);

  function parseRegion(value: string | null): Region {
    const region = value ?? "cn";
    if (!(REGIONS as readonly string[]).includes(region)) throw new HttpError(400, "不支持的市场区域");
    return region as Region;
  }

  const api: DashboardApi = async (rest, method, query, readBody, requestSignal) => {
    const signals = [abort.signal];
    if (requestSignal) signals.push(requestSignal);
    const timeoutMs = REQUEST_TIMEOUT_MS.get(rest);
    const deadline = timeoutMs === undefined ? undefined : AbortSignal.timeout(timeoutMs);
    if (deadline) signals.push(deadline);
    const signal = signals.length === 1 ? abort.signal : AbortSignal.any(signals);
    const reply = (status: number, value: unknown) => ({ status, value });
    try {
      if (rest === "/api/snapshot") {
        if (method !== "GET") return reply(405, { error: "Method not allowed" });
        return reply(200, snapshot(parseRegion(query.get("region"))));
      }
      if (rest === "/api/research") {
        if (method !== "POST") return reply(405, { error: "Method not allowed" });
        return await analyze(query, readBody, signal);
      }
      if (rest === "/api/fundamentals") {
        if (method !== "GET") return reply(405, { error: "Method not allowed" });
        const symbol = watchlistLookup(cachedWatchlist())(query.get("symbol"));
        if (!symbol) return reply(404, { error: "请先加入自选" });
        if (needsListingCheck(symbol)) await checkListing(symbol, limiter, signal);
        const result = await loadFundamentals(symbol, query.get("view"), (script, args) =>
          interactive(limiter, signal, async () => {
            rejectKnownFund(symbol);
            return runPy(script, args, 14_000, signal);
          }), { freq: query.get("freq") });
        rejectKnownFund(symbol);
        // A calendar may still have useful partial results when one source times out.
        if (result.status !== 200 || requestSignal?.aborted || abort.signal.aborted) signal.throwIfAborted();
        return result;
      }
      if (rest === "/api/refresh") {
        if (method !== "POST") return reply(405, { error: "Method not allowed" });
        market.refresh();
        return reply(202, { ok: true, pending: pendingJobs() });
      }
      if (rest === "/api/watchlist") {
        if (method === "GET") return reply(200, { symbols: cachedWatchlist() });
        if (method === "POST") {
          const text = await readBody(signal);
          let body: { op?: string; symbols?: unknown } | null;
          try { body = JSON.parse(text || "{}"); }
          catch { throw new HttpError(400, "JSON 请求格式不正确"); }
          if (!body?.op) throw new HttpError(400, "必须指定 add 或 remove 操作");
          const symbols = await store.update(body.op, body.symbols, signal);
          kick();
          return reply(200, { symbols });
        }
        return reply(405, { error: "Method not allowed" });
      }
      if (rest === "/api/comparison") {
        if (method !== "GET") return reply(405, { error: "Method not allowed" });
        const lookup = watchlistLookup(cachedWatchlist());
        const symbols = query.getAll("symbol").map(s => lookup(s) ?? "");
        if (symbols.length < 2 || symbols.length > MAX_COMPARISON || symbols.includes("") || new Set(symbols).size !== symbols.length) {
          throw new HttpError(400, "请选择 2 至 6 只不同的自选标的");
        }
        const histories: Record<string, unknown> = {};
        for (const symbol of symbols) {
          const item = watchItem(symbol);
          if (!hasComparableTrend(item)) {
            throw new HttpError(409, `${symbol} 暂无可比走势`);
          }
          histories[symbol] = item.trend.slice(-30);
        }
        const raw = await runAnalysis("comparison", { histories }, signal);
        signal.throwIfAborted();
        const result = parseJson(raw);
        if (!result || typeof result !== "object" || !("series" in result)) throw new HttpError(502, "走势对比暂不可用");
        return reply(200, result);
      }
      if (rest === "/api/calendar") {
        if (method !== "GET") return reply(405, { error: "Method not allowed" });
        const daysParam = (query.get("days") ?? "").trim();
        const rawDays = daysParam ? Number(daysParam) : 7;
        const days = Number.isFinite(rawDays) && rawDays > 0 ? Math.max(1, Math.min(14, Math.trunc(rawDays))) : 7;
        const watchArg = cachedWatchlist().join(",");
        const raw = await interactive(limiter, signal, () =>
          runPy("trading_calendar.py", ["events", "--days", String(days), "--watchlist", watchArg], 14_000, signal));
        signal.throwIfAborted();
        const result = parseJson(raw);
        if (!result || typeof result !== "object" || !Array.isArray((result as { days?: unknown }).days)) {
          throw new HttpError(502, "财经日历暂不可用");
        }
        const cal = result as Record<string, unknown>;
        return reply(200, { ...cal, warnings: cleanWarnings(cal.warnings) });
      }
      if (rest === "/api/search") {
        if (method !== "GET") return reply(405, { error: "Method not allowed" });
        const q = (query.get("q") ?? "").trim();
        if (!q) return reply(200, { query: "", results: [] });
        if (q.length > 64) throw new HttpError(400, "搜索关键词过长");
        const parsed = await searchListings(q, limiter, 15_000, signal);
        signal.throwIfAborted();
        if (!Array.isArray(parsed)) {
          const err = (parsed as { error?: unknown } | null)?.error;
          throw new HttpError(502, typeof err === "string" ? err : "搜索服务暂时不可用");
        }
        const results = parsed
          .filter((item): item is { code: string; name?: string; score?: number } => typeof item?.code === "string" && item.code.length > 0)
          .map(item => ({
            symbol: item.code,
            name: typeof item.name === "string" ? item.name : item.code,
            region: symbolRegion(item.code),
            score: typeof item.score === "number" ? item.score : null,
          }));
        return reply(200, { query: q, results });
      }
      return reply(404, { error: "Not found" });
    } catch (error) {
      if (deadline?.aborted) return reply(504, { error: "查询超时，请稍后重试" });
      if (signal.aborted) return reply(499, { error: "请求已取消" });
      if (error instanceof HttpError) return reply(error.status, { error: error.message });
      return reply(500, { error: "仪表盘服务暂时不可用" });
    }
  };

  function dispose() {
    market.dispose();
    jobs.dispose();
    abort.abort();
  }

  return { api, tick, settle, dispose };
}
