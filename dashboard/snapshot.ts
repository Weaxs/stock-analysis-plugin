import { HttpError, parseJson, type DashboardJobs, type RunPy } from "./jobs.js";
import { readDigest } from "./watchlist-store.js";
import { supportsFundamentals, type Quote } from "./web/types.js";

export const REGIONS = ["cn", "hk", "us", "jp", "kr", "tw"] as const;
export type Region = (typeof REGIONS)[number];
type WatchRegion = Region | "fund" | "advisor";
const STATS_MARKETS = { cn: "A", hk: "HK", us: "US" } as const;
type StatsRegion = keyof typeof STATS_MARKETS;
const TICK_MS = 10_000;
const SECOND = 1000;
const MINUTE = 60 * SECOND;

// Fixed index lists: the browser can only name a region, never a symbol or command.
const CN_INDEX_SYMBOLS = ["sh000001", "sz399001", "sz399006", "sh000688", "sh000300", "sh000016"];
export const INDEX_SYMBOLS: Record<Region, string[]> = {
  cn: CN_INDEX_SYMBOLS,
  hk: ["^HSI", "^HSCE", "^HSTECH"],
  us: ["^DJI", "^IXIC", "^GSPC", "^RUT"],
  jp: ["^N225", "^TOPX"],
  kr: ["^KS11", "^KQ11"],
  tw: ["^TWII"],
};
const RIBBON: Array<[Region, string]> = [
  ["cn", "sh000001"], ["cn", "sz399001"], ["cn", "sz399006"],
  ["hk", "^HSI"], ["hk", "^HSTECH"],
  ["us", "^IXIC"], ["us", "^GSPC"], ["us", "^DJI"],
  ["jp", "^N225"], ["kr", "^KS11"], ["tw", "^TWII"],
];
const TRADING_PHASES = new Set(["morning", "afternoon", "intraday"]);
const UPDATE_CHECK_MS = 60 * MINUTE;
const UPDATE_RETRY_MS = 30 * SECOND;
export const RELEASE_VERSION = /^(\d+)\.(\d+)\.(\d+)$/;

export interface PluginVersion {
  name: string;
  version: string;
  latest?: (knownUpdate: string | null) => Promise<string | null>;
}

export function isNewerVersion(candidate: string, current: string): boolean {
  const parse = (value: string) => RELEASE_VERSION.exec(value)?.slice(1).map(Number);
  const next = parse(candidate);
  const now = parse(current);
  if (!next || !now) return false;
  const index = next.findIndex((part, i) => part !== now[i]);
  return index >= 0 && next[index] > now[index];
}

export function symbolRegion(symbol: string): Region | "advisor" {
  if (/^TIAA\d{6}$/i.test(symbol)) return "advisor";
  if (/^(?:sh|sz|bj)?\d{6}$/.test(symbol)) return "cn";
  if (/\.HK$/.test(symbol)) return "hk";
  if (/\.T$/.test(symbol)) return "jp";
  if (/\.K[SQ]$/.test(symbol)) return "kr";
  if (/\.TWO?$/.test(symbol)) return "tw";
  return "us";
}

/** Provider messages may reach the page; paths, stacks and long bodies never do. */
function safeError(value: unknown, fallback: string): string {
  return typeof value === "string" && value && value.length <= 160 && !/[/\\\n]/.test(value) ? value : fallback;
}

type Kind = "phase" | "quote" | "indices" | "trend" | "sectors" | "stats";
interface Slot {
  value: unknown;
  listedUntil?: number;
  error: string | null;
  updatedAt: number;
  checkedAt: number;
  running: boolean;
  force: boolean;
  failures: number;
}
interface Job {
  key: string;
  kind: Kind;
  region: WatchRegion;
  priority: number;
  run: () => Promise<unknown>;
  /** Shares a limiter slot through a quotes/klines batch instead of taking its own. */
  batched?: boolean;
}

function trendRows(value: unknown): Array<{ date: string; close: number }> {
  if (!Array.isArray(value)) throw new Error("K线数据格式不正确");
  return value
    .map(row => ({ date: String(row?.date ?? ""), close: Number(row?.close) }))
    .filter(row => Number.isFinite(row.close) && row.close > 0);
}

export interface SnapshotOptions {
  digestFile?: string;
  runPy: RunPy;
  /** Start the resident background warmer (production). Tests drive `tick()` directly. */
  warm?: boolean;
  plugin?: PluginVersion;
}

export function createSnapshot(options: SnapshotOptions, cachedWatchlist: () => string[], jobsQueue: DashboardJobs, signal: AbortSignal) {
  const { limiter, pendingJobs } = jobsQueue;
  const { runPy, plugin } = options;
  const slots = new Map<string, Slot>();
  const inflight = new Set<Promise<void>>();
  let viewedRegion: Region = "cn";
  let lastSeen = 0;

  const slot = (key: string): Slot => {
    let value = slots.get(key);
    if (!value) slots.set(key, value = { value: null, error: null, updatedAt: 0, checkedAt: 0, running: false, force: false, failures: 0 });
    return value;
  };

  const trading = (region: WatchRegion) => TRADING_PHASES.has((slots.get(`phase:${region}`)?.value as { phase?: string } | null)?.phase ?? "");

  function watchRegion(symbol: string): WatchRegion {
    const quote = slots.get(`quote:${symbol}`)?.value as { asset_type?: string } | null;
    return quote?.asset_type === "open_end_fund" ? "fund" : symbolRegion(symbol);
  }

  function rejectKnownFund(symbol: string) {
    const region = watchRegion(symbol);
    const quote = slots.get(`quote:${symbol}`)?.value as Quote | null | undefined;
    if (!supportsFundamentals({ symbol, region, quote: quote ?? null })) throw new HttpError(400, "该标的不支持个股财务分析");
  }

  // Only bare six-digit codes can fall back from exchange quotes to open-end fund NAV.
  function needsListingCheck(symbol: string) {
    rejectKnownFund(symbol);
    if (!/^\d{6}$/.test(symbol)) return false;
    const quote = slots.get(`quote:${symbol}`);
    if (quote?.listedUntil && quote.listedUntil > Date.now()) return false;
    const price = (quote?.value as Quote | null)?.price;
    return !(typeof price === "number" && Number.isFinite(price) && price > 0);
  }

  /** How long a successful value stays fresh: tight while the market trades and someone watches. */
  function freshFor(kind: Kind, region: WatchRegion): number {
    const open = trading(region);
    const watched = Date.now() - lastSeen < 2 * MINUTE;
    if (kind === "phase") return watched ? MINUTE : 5 * MINUTE;
    // Weekends and holidays: nothing moves, so the resident warmer barely runs.
    if ((slots.get(`phase:${region}`)?.value as { phase?: string } | null)?.phase === "closed") return 2 * 60 * MINUTE;
    switch (kind) {
      case "quote":
      case "indices": return open ? (watched ? 30 * SECOND : 5 * MINUTE) : 30 * MINUTE;
      case "trend": return open ? 10 * MINUTE : 60 * MINUTE;
      case "sectors": return open ? (watched ? MINUTE : 5 * MINUTE) : 30 * MINUTE;
      case "stats": return open ? (watched ? 2 * MINUTE : 10 * MINUTE) : 60 * MINUTE;
    }
  }

  const py = async (script: string, args: string[], timeoutMs: number) => parseJson(await runPy(script, args, timeoutMs, signal));

  const pendingBatches = new Map<string, Array<{ symbol: string; priority: number; resolve: (value: unknown) => void; reject: (error: unknown) => void }>>();
  /**
   * Every quote due in one tick shares one `stock_data.py quotes` process, and every trend one `klines`
   * process per region (<= 30 watchlist + 6 index codes; the CLI takes 40).
   */
  function batched(command: "quotes" | "klines", group: string, symbol: string, priority: number): Promise<unknown> {
    const key = `${command}:${group}`;
    return new Promise((resolve, reject) => {
      let batch = pendingBatches.get(key);
      if (!batch) {
        pendingBatches.set(key, batch = []);
        queueMicrotask(() => flushBatch(command, key));
      }
      batch.push({ symbol, priority, resolve, reject });
    });
  }
  function flushBatch(command: "quotes" | "klines", key: string) {
    const batch = pendingBatches.get(key);
    if (!batch) return;
    pendingBatches.delete(key);
    const args = [command, batch.map(item => item.symbol).join(","), ...(command === "klines" ? ["--count", "30"] : ["--watchlist"])];
    // The CLI times out slow rows itself after 30 s, so one hung provider cannot fail the whole batch.
    limiter.run(Math.min(...batch.map(item => item.priority)), () => py("stock_data.py", args, 40_000)).then(
      rows => {
        if (!Array.isArray(rows) || rows.length !== batch.length) {
          throw new Error(safeError((rows as { error?: unknown } | null)?.error, command === "quotes" ? "报价数据格式不正确" : "K线数据格式不正确"));
        }
        batch.forEach((item, index) => item.resolve(rows[index]));
      },
    ).catch(error => batch.forEach(item => item.reject(error)));
  }

  function quoteJob(symbol: string, priority: number): Job {
    const region = watchRegion(symbol);
    return {
      key: `quote:${symbol}`, kind: "quote", region, priority, batched: true,
      // Per-region batches: slow overseas/fund/advisor quotes must not hold up A-share quotes.
      run: async () => {
        const value = await batched("quotes", region, symbol, priority) as Record<string, unknown> | null;
        if (!value || typeof value !== "object" || Array.isArray(value)) throw new Error("报价数据格式不正确");
        if (value.error) throw new Error(safeError(value.error, "报价暂不可用"));
        return { ...value, symbol };
      },
    };
  }

  function trendJob(symbol: string, region: Region, priority: number): Job {
    return {
      key: `trend:${symbol}`, kind: "trend", region, priority, batched: true,
      // Per-region batches: Yahoo-backed regions regularly need 20-30 s from mainland networks and must not hold up A-share charts.
      run: async () => {
        const value = await batched("klines", region, symbol, priority);
        if (value && typeof value === "object" && !Array.isArray(value) && "error" in value) {
          throw new Error(safeError((value as { error?: unknown }).error, "K线暂不可用"));
        }
        return trendRows(value);
      },
    };
  }

  function jobs(symbols: string[]): Job[] {
    const list: Job[] = [];
    for (const region of REGIONS) {
      list.push({
        key: `phase:${region}`, kind: "phase", region, priority: 0,
        run: async () => {
          const value = await py("trading_calendar.py", ["phase", region.toUpperCase()], 10_000);
          if (!value || typeof value !== "object" || Array.isArray(value) || "error" in value) {
            throw new Error("交易阶段暂不可用");
          }
          return value;
        },
      });
    }
    for (const symbol of symbols) list.push(quoteJob(symbol, 1));
    for (const region of REGIONS) {
      const indexPriority = region === viewedRegion ? 1 : 2;
      if (region === "cn") {
        for (const code of CN_INDEX_SYMBOLS) list.push(quoteJob(code, indexPriority));
      } else {
        list.push({
          key: `indices:${region}`, kind: "indices", region, priority: indexPriority,
          run: async () => {
            const value = await py("stock_data.py", ["market_indices", "--region", region], 60_000);
            if (!Array.isArray(value)) throw new Error(safeError((value as { error?: unknown })?.error, "指数暂不可用"));
            return value;
          },
        });
      }
    }
    for (const symbol of symbols) {
      const region = watchRegion(symbol);
      if (region !== "fund" && region !== "advisor") list.push(trendJob(symbol, region, 3));
    }
    for (const region of REGIONS) {
      for (const code of INDEX_SYMBOLS[region]) {
        const ribbon = RIBBON.some(([, item]) => item === code);
        list.push(trendJob(code, region, ribbon || region === viewedRegion ? 3 : 4));
      }
    }
    list.push({
      key: "sectors", kind: "sectors", region: "cn", priority: 4,
      run: async () => {
        const value = await py("stock_data.py", ["sector_rankings", "--top", "5", "--direction", "both", "--board-type", "industry"], 25_000) as Record<string, unknown>;
        if (!value || !Array.isArray(value.top)) throw new Error(safeError(value?.error, "行业排行暂不可用"));
        return { top: value.top, bottom: Array.isArray(value.bottom) ? value.bottom : [] };
      },
    });
    for (const [region, market] of Object.entries(STATS_MARKETS) as Array<[StatsRegion, string]>) {
      list.push({
        // First-viewport content (the breadth strip shows all three markets), so it rides the first wave.
        key: `stats:${region}`, kind: "stats", region, priority: 2,
        run: async () => {
          const value = await py("stock_data.py", ["market_stats", "--market", market], 60_000) as Record<string, unknown>;
          if (!value || typeof value !== "object" || value.error) throw new Error(safeError(value?.error, "市场宽度暂不可用"));
          return value;
        },
      });
    }
    const unique = new Map<string, Job>();
    for (const job of list) {
      const previous = unique.get(job.key);
      if (!previous || job.priority < previous.priority) unique.set(job.key, job);
    }
    return [...unique.values()];
  }

  function due(job: Job, now: number): boolean {
    const entry = slot(job.key);
    if (entry.running) return false;
    if (entry.force || entry.checkedAt === 0) return true;
    const fresh = freshFor(job.kind, job.region);
    // Failures retry after 1, 2, 4… minutes so a flaky provider cannot monopolise the workers.
    const retry = Math.min(fresh, MINUTE * 2 ** Math.min(entry.failures - 1, 5));
    return now - entry.checkedAt >= (entry.error ? retry : fresh);
  }

  function start(job: Job) {
    const entry = slot(job.key);
    entry.running = true;
    entry.force = false;
    const task = (job.batched ? job.run() : limiter.run(job.priority, job.run)).then(
      value => {
        entry.value = value;
        entry.error = null;
        entry.failures = 0;
        entry.updatedAt = Date.now();
      },
      error => {
        // Keep the last good value; the page marks it as possibly stale.
        entry.error = safeError(error instanceof Error ? error.message : null, "数据暂不可用");
        entry.failures++;
      },
    ).finally(() => {
      entry.running = false;
      entry.checkedAt = Date.now();
      inflight.delete(task);
    });
    inflight.add(task);
    return task;
  }

  function currentSymbols(): string[] {
    try { return cachedWatchlist(); } catch { return []; }
  }

  /** Start every due job; resolves when the jobs started by this tick finish. */
  async function tick(): Promise<void> {
    if (signal.aborted) return;
    const symbols = currentSymbols();
    const list = jobs(symbols);
    const keep = new Set(list.map(job => job.key));
    for (const key of slots.keys()) if (!keep.has(key) && !slots.get(key)!.running) slots.delete(key);
    const now = Date.now();
    const started = limiter.hold(() => {
      const tasks = list.filter(job => due(job, now)).sort((a, b) => a.priority - b.priority).map(start);
      // Submit queued quote/kline batches before releasing limiter dispatch so priority-1 quotes
      // enter workers ahead of priority-2 overseas index jobs.
      for (const key of [...pendingBatches.keys()]) {
        flushBatch(key.startsWith("quotes:") ? "quotes" : "klines", key);
      }
      return tasks;
    });
    await Promise.all(started);
  }

  async function settle() {
    while (inflight.size) await Promise.all([...inflight]);
  }

  const kick = () => { void tick(); };

  let latestUpdate: string | null = null;
  let nextVersionCheckAt = 0;
  let versionCheckRunning = false;
  async function checkLatest(force = false) {
    if (!plugin?.latest || signal.aborted || versionCheckRunning || (!force && Date.now() < nextVersionCheckAt)) return;
    versionCheckRunning = true;
    let delay = UPDATE_RETRY_MS;
    try {
      const value = await plugin.latest(latestUpdate);
      if (value) {
        latestUpdate = isNewerVersion(value, plugin.version) ? value : null;
        delay = UPDATE_CHECK_MS;
      }
    } catch {
      // Keep the last known update if the version check fails.
    } finally {
      nextVersionCheckAt = Date.now() + delay;
      versionCheckRunning = false;
    }
  }

  function slotView(key: string) {
    const entry = slots.get(key);
    return {
      value: entry?.value ?? null,
      error: entry?.error ?? null,
      updatedAt: entry?.updatedAt ? new Date(entry.updatedAt).toISOString() : null,
      loading: !entry || entry.running || entry.checkedAt === 0,
    };
  }

  function indexRow(region: Region, code: string) {
    const trend = slotView(`trend:${code}`);
    if (region === "cn") {
      const quote = slotView(`quote:${code}`);
      return { region, code, quote: quote.value, error: quote.error, loading: quote.loading, updatedAt: quote.updatedAt, trend: trend.value };
    }
    const indices = slotView(`indices:${region}`);
    const quote = Array.isArray(indices.value) ? indices.value.find((row: { code?: string }) => row?.code === code) ?? null : null;
    return { region, code, quote, error: indices.error, loading: indices.loading, updatedAt: indices.updatedAt, trend: trend.value };
  }

  function watchItem(symbol: string) {
    const quote = slotView(`quote:${symbol}`);
    const trend = slotView(`trend:${symbol}`);
    const region = watchRegion(symbol);
    const { trend: navTrend, ...quoteFields } = (quote.value ?? {}) as Record<string, unknown>;
    const fundTrend = Array.isArray(navTrend) ? trendRows(navTrend) : null;
    return {
      symbol,
      region,
      quote: quote.value ? quoteFields : null,
      quoteError: quote.error,
      quoteLoading: quote.loading,
      trend: region === "fund" ? fundTrend : trend.value,
      trendError: region === "fund" ? null : trend.error,
    };
  }

  function snapshot(region: Region) {
    lastSeen = Date.now();
    viewedRegion = region;
    const symbols = cachedWatchlist();
    kick();
    void checkLatest();
    return {
      digest: options.digestFile ? readDigest(options.digestFile, symbols) : undefined,
      watchlist: symbols.map(watchItem),
      ribbon: RIBBON.map(([item, code]) => indexRow(item, code)),
      phases: Object.fromEntries(REGIONS.map(item => {
        const phase = slotView(`phase:${item}`);
        return [item, phase.error ? null : phase.value];
      })),
      market: { region, indices: INDEX_SYMBOLS[region].map(code => indexRow(region, code)) },
      // Breadth exists for A/HK/US and sectors for A only; other regions stay honest blanks.
      stats: Object.fromEntries(Object.keys(STATS_MARKETS).map(item => [item, slotView(`stats:${item}`)])),
      sectors: slotView("sectors"),
      pending: pendingJobs(),
      plugin: plugin ? {
        name: plugin.name,
        version: plugin.version,
        latest: latestUpdate,
      } : null,
      fetchedAt: new Date().toISOString(),
    };
  }

  let timer: NodeJS.Timeout | undefined;
  if (options.warm) {
    kick();
    timer = setInterval(kick, TICK_MS);
    timer.unref();
  }


  function refresh() {
    for (const entry of slots.values()) if (!entry.running) entry.force = true;
    kick();
    void checkLatest(true);
  }

  function markListed(symbol: string) {
    slot(`quote:${symbol}`).listedUntil = Date.now() + 30 * MINUTE;
  }

  return {
    snapshot, tick, settle, kick, refresh, watchItem, rejectKnownFund, needsListingCheck, markListed,
    dispose() { if (timer) clearInterval(timer); },
  };
}
