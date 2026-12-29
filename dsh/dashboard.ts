import { accessSync, constants, existsSync, mkdirSync, readdirSync, readFileSync, renameSync, rmdirSync, rmSync, statSync, writeFileSync } from "node:fs";
import { homedir } from "node:os";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { createHash, randomUUID } from "node:crypto";
import type { IncomingMessage, ServerResponse } from "node:http";
import type { Context } from "@deepseek-ai/cordis";

import { withJsonInput } from "../scripts/json-input.mjs";
import { failureMessage } from "../scripts/cli-json.mjs";
import { cleanWarnings, loadFundamentals } from "./fundamentals.js";
import {
  classShareKey, defaultCnSymbol, distinctResearchSymbols, hasComparableTrend,
  MAX_COMPARISON, MAX_PARALLEL_RESEARCH, researchSymbol, type Quote,
} from "./web/types.js";

export const DASHBOARD_BASE = "/stock-analysis";
export type RunPy = (script: string, args: string[], timeoutMs?: number, signal?: AbortSignal) => Promise<string>;

export const REGIONS = ["cn", "hk", "us", "jp", "kr", "tw"] as const;
export type Region = (typeof REGIONS)[number];
type WatchRegion = Region | "fund" | "advisor";
const STATS_MARKETS = { cn: "A", hk: "HK", us: "US" } as const;
type StatsRegion = keyof typeof STATS_MARKETS;
const STATIC_FILES = new Map([
  ["/", ["index.html", "text/html; charset=utf-8"]],
  ["/app.js", ["app.js", "text/javascript; charset=utf-8"]],
  ["/style.css", ["style.css", "text/css; charset=utf-8"]],
] as const);
const MAX_WATCHLIST = 30;
const MAX_MARKET_JOBS = 4;
const INTERACTIVE = -1;
// The shared Python commands also support other operations, such as SOTP and listing premiums.
const DCF_FIELDS = new Set([
  "currency", "units", "reverse", "current_price", "diluted_shares", "base_revenue",
  "cash", "debt", "minority_interests", "sales_to_capital", "revenue_growth", "operating_margin",
  "tax_rate", "wacc", "terminal_wacc", "terminal_growth", "terminal_roic",
]);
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
const NPM_REGISTRY = "https://registry.npmjs.org";
const RELEASE_VERSION = /^(\d+)\.(\d+)\.(\d+)$/;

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

class HttpError extends Error {
  constructor(readonly status: number, message: string) {
    super(message);
  }
}

function assertApiAccess(req: IncomingMessage) {
  let hostname = "";
  try { hostname = new URL(`http://${req.headers.host}`).hostname.replace(/^\[|\]$/g, "").split("%")[0]; } catch { /* rejected below */ }
  if (!["127.0.0.1", "localhost", "::1"].includes(hostname)) throw new HttpError(403, "只允许本机访问仪表盘 API");
  const site = req.headers["sec-fetch-site"];
  if (site && !["same-origin", "none"].includes(site)) throw new HttpError(403, "只允许同源页面访问仪表盘 API");
  const origin = req.headers.origin;
  if (origin && origin.replace(/^https?:\/\//, "") !== req.headers.host) throw new HttpError(403, "只允许同源页面访问仪表盘 API");
}

function normalizeSymbol(value: unknown): string {
  if (typeof value !== "string") throw new HttpError(400, "股票代码必须是字符串");
  const upper = value.trim().toUpperCase();
  if (!/^[A-Z0-9][A-Z0-9.-]{0,31}$/.test(upper)) throw new HttpError(400, "股票代码格式不正确");
  return /^(?:SH|SZ|BJ)\d{6}$/.test(upper) ? upper.toLowerCase() : upper;
}

export function normalizeWatchlist(input: unknown): string[] {
  if (!Array.isArray(input)) throw new HttpError(400, "symbols 必须是股票代码数组");
  // Keyed by quote symbol: 600519 and sh600519 (also in older saved files) are one stock; the first spelling stays.
  const unique = new Map<string, string>();
  for (const value of input) {
    const symbol = normalizeSymbol(value);
    const key = dashboardQuoteSymbol(symbol);
    if (!unique.has(key)) unique.set(key, symbol);
  }
  const symbols = [...unique.values()];
  if (symbols.length > MAX_WATCHLIST) throw new HttpError(400, `自选股最多保存 ${MAX_WATCHLIST} 只`);
  return symbols;
}

export function readWatchlist(file: string): string[] {
  let raw: string;
  try {
    raw = readFileSync(file, "utf8");
  } catch (error) {
    if ((error as { code?: string }).code === "ENOENT") return [];
    throw new HttpError(500, "无法读取自选股文件");
  }
  try {
    const { version = 1, symbols, instruments } = JSON.parse(raw);
    if (version !== 1 && version !== 2) throw new HttpError(500, "不支持的自选股文件版本");
    if (version === 2 ? symbols !== undefined : instruments !== undefined) {
      throw new HttpError(500, "自选股字段与文件版本不符");
    }
    if (version === 2 && !Array.isArray(instruments)) throw new HttpError(500, "instruments 必须是股票代码数组");
    return normalizeWatchlist(version === 2 ? instruments : symbols);
  } catch (error) {
    if (error instanceof HttpError) throw new HttpError(500, error.message);
    throw new HttpError(500, "自选股文件已损坏，请先修复或移走该文件");
  }
}

const INDEX_399 = /^(?:sz)?(399\d{3})$/;

export function writeWatchlist(file: string, input: unknown): string[] {
  readWatchlist(file);
  const symbols = normalizeWatchlist(input);
  mkdirSync(dirname(file), { recursive: true });
  // Legacy writers ignore version but refuse files without a symbols array.
  const hasPair = symbols.some(s => INDEX_399.test(s) && symbols.includes("sz" + s));
  const payload = hasPair ? { version: 2, instruments: symbols } : { version: 1, symbols };
  const temp = `${file}.${process.pid}-${randomUUID()}.tmp`;
  try {
    writeFileSync(temp, `${JSON.stringify(payload, null, 2)}\n`, { encoding: "utf8", mode: 0o600 });
    renameSync(temp, file);
  } finally {
    rmSync(temp, { force: true });
  }
  return symbols;
}

function recoverWatchlistLock(lock: string, staging: string): void {
  try {
    const entries = readdirSync(lock);
    if (!entries.length) {
      // Anonymous locks may belong to older writers or interrupted recoveries.
      if (Date.now() - statSync(lock).mtimeMs <= 30_000) return;
    } else {
      const owner = entries.length === 1 && /^([1-9]\d*)-[a-f0-9-]{36}$/.exec(entries[0]);
      if (!owner) return;
      try {
        process.kill(Number(owner[1]), 0);
        return;
      } catch (error) {
        if ((error as NodeJS.ErrnoException).code !== "ESRCH") return;
      }
      // Retire only this dead marker. Recovery never grants permission to write.
      try {
        renameSync(join(lock, entries[0]), join(staging, "retired"));
      } catch (error) {
        if ((error as NodeJS.ErrnoException).code === "EPERM" && !readdirSync(lock).includes(entries[0])) return;
        throw error;
      }
    }
    // A competing writer may have already published a new nonempty lock.
    try {
      rmdirSync(lock);
    } catch (error) {
      const code = (error as NodeJS.ErrnoException).code;
      if (code !== "ENOTEMPTY" && code !== "EEXIST" && !(code === "EPERM" && readdirSync(lock).length)) throw error;
    }
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code !== "ENOENT") throw error;
  }
}

async function withWatchlistLock<T>(file: string, signal: AbortSignal | undefined, work: () => T): Promise<T> {
  const lock = file + ".lock";
  const owner = `${process.pid}-${randomUUID()}`;
  const staging = `${lock}.${owner}`;
  // Publish a nonempty directory atomically, so a crash cannot leave an anonymous acquisition.
  const pending = join(staging, "pending");
  mkdirSync(join(pending, owner), { recursive: true });
  try {
    for (let attempt = 0; ; attempt++) {
      signal?.throwIfAborted();
      if (existsSync(lock)) {
        recoverWatchlistLock(lock, staging);
      } else {
        try {
          renameSync(pending, lock);
          break;
        } catch (error) {
          const code = (error as NodeJS.ErrnoException).code;
          if (code !== "ENOTEMPTY" && code !== "EEXIST" && !(code === "EPERM" && existsSync(lock))) throw error;
        }
      }
      if (attempt >= 200) throw new HttpError(503, "自选股文件已锁定，请稍后重试。若持续失败，请停止所有写入进程后检查 .lock 目录");
      await new Promise(resolve => setTimeout(resolve, 25));
    }
    try {
      return work();
    } finally {
      renameSync(lock, join(staging, "released"));
    }
  } finally {
    rmSync(staging, { recursive: true, force: true });
  }
}

export async function updateWatchlist(file: string, op: string, input: unknown, signal?: AbortSignal): Promise<string[]> {
  const symbols = normalizeWatchlist(input);
  return withWatchlistLock(file, signal, () => {
    const current = readWatchlist(file);
    if (op === "add") return writeWatchlist(file, [...current, ...symbols]);
    if (op === "remove") {
      const removed = new Set(symbols.map(dashboardQuoteSymbol));
      return writeWatchlist(file, current.filter(symbol => !removed.has(dashboardQuoteSymbol(symbol))));
    }
    throw new HttpError(400, "不支持自选股操作");
  });
}

function sendJson(res: ServerResponse, status: number, value: unknown) {
  res.writeHead(status, { "content-type": "application/json; charset=utf-8", "cache-control": "no-store" });
  res.end(JSON.stringify(value));
}

const MAX_BODY = 16 * 1024;
async function readBodyText(req: IncomingMessage, signal: AbortSignal): Promise<string> {
  if (!/^application\/json\b/.test(req.headers["content-type"] ?? "")) throw new HttpError(415, "请使用 JSON 请求");
  signal.throwIfAborted();
  return new Promise((resolve, reject) => {
    let size = 0;
    const chunks: Buffer[] = [];
    function cleanup() {
      signal.removeEventListener("abort", abort);
      req.off("data", data);
      req.off("end", end);
      req.off("error", fail);
    }
    function fail(error: unknown) {
      cleanup();
      reject(error);
    }
    function abort() { fail(signal.reason); }
    function data(chunk: Buffer) {
      size += chunk.length;
      if (size > MAX_BODY) fail(new HttpError(413, "请求内容过大"));
      else chunks.push(chunk);
    }
    function end() {
      cleanup();
      resolve(Buffer.concat(chunks).toString("utf8"));
    }
    signal.addEventListener("abort", abort, { once: true });
    req.on("data", data);
    req.once("end", end);
    req.once("error", fail);
  });
}

export function dashboardQuoteSymbol(symbol: string): string {
  if (/^\d{1,5}\.HK$/.test(symbol)) return symbol.slice(0, -3).padStart(5, "0") + ".HK";
  // A bare 399xxx uses stock history, while sz399xxx explicitly requests index history.
  if (!/^\d{6}$/.test(symbol) || INDEX_399.test(symbol)) return classShareKey(symbol);
  return defaultCnSymbol(symbol);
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

/** Small priority queue so a burst of trend/stat work never delays quotes. */
function createPriorityLimiter(limit: number) {
  let active = 0;
  let background = 0;
  let held = 0;
  const waiting: Array<{ priority: number; start: () => void; cancel: () => void }> = [];
  const next = () => {
    if (held > 0) return;
    while (active < limit && waiting.length) {
      waiting.sort((a, b) => a.priority - b.priority);
      // Background refreshes leave one slot free for a new user request. When all
      // workers are serving users, the first vacancy goes to any waiting refresh.
      if (waiting[0].priority !== INTERACTIVE && background >= limit - 1) return;
      const refresh = background === 0 && active === limit - 1
        ? waiting.findIndex(job => job.priority !== INTERACTIVE) : -1;
      active++;
      waiting.splice(Math.max(0, refresh), 1)[0].start();
    }
  };
  return {
    run<T>(priority: number, fn: () => Promise<T>, signal?: AbortSignal): Promise<T> {
      return new Promise<T>((resolve, reject) => {
        signal?.throwIfAborted();
        const cancel = () => {
          const index = waiting.indexOf(job);
          if (index >= 0) waiting.splice(index, 1);
          reject(new Error("仪表盘请求已停止"));
        };
        const job = {
          priority,
          start: () => {
            signal?.removeEventListener("abort", cancel);
            if (priority !== INTERACTIVE) background++;
            fn().then(resolve, reject).finally(() => {
              if (priority !== INTERACTIVE) background--;
              active--;
              next();
            });
          },
          cancel,
        };
        waiting.push(job);
        signal?.addEventListener("abort", cancel, { once: true });
        next();
      });
    },
    /** Defer dispatch while a scheduling turn enqueues batched and unbatched jobs together. */
    hold<T>(fn: () => T): T {
      held++;
      try { return fn(); } finally { held--; next(); }
    },
    /** Settle queued jobs without starting them. */
    clear() { for (const job of waiting.splice(0)) job.cancel(); },
    get pendingRefreshes() { return background + waiting.filter(job => job.priority !== INTERACTIVE).length; },
  };
}

function parseJson(raw: string): unknown {
  try { return JSON.parse(raw); } catch { return { error: "行情命令返回了无法解析的数据" }; }
}

function trendRows(value: unknown): Array<{ date: string; close: number }> {
  if (!Array.isArray(value)) throw new Error("K线数据格式不正确");
  return value
    .map(row => ({ date: String(row?.date ?? ""), close: Number(row?.close) }))
    .filter(row => Number.isFinite(row.close) && row.close > 0);
}

// Only the host writes research state. Expose the dated, public summary of watched symbols.
function readDigest(file: string, symbols: string[]): import("./web/types.js").WatchDigest {
  try {
    const { expiresAt, identityVersion = 1, items, alerts } = JSON.parse(readFileSync(file, "utf8"));
    // v1 readers ignore version fields. A distinct array key makes them reject v2 safely.
    if (identityVersion !== 1 && identityVersion !== 2) throw new Error();
    const legacy = identityVersion === 1;
    if (legacy ? alerts !== undefined : items !== undefined) throw new Error();
    const entries = legacy ? items : alerts;
    const dated = (value: unknown) => typeof value === "string" && /(?:Z|[+-]\d\d:\d\d)$/.test(value) && Number.isFinite(Date.parse(value));
    if (!dated(expiresAt) || !Array.isArray(entries)) throw new Error();
    if (Date.parse(expiresAt) <= Date.now()) return { items: [], warning: "跟踪摘要已过期，请重新复核" };
    const watched = new Map(symbols.map(s => [dashboardQuoteSymbol(s), s]));
    let warning: string | undefined;
    const matched = entries.flatMap(({ symbol, kind, summary, source, asOf }) => {
      if (![symbol, summary, source].every(s => typeof s === "string" && s.trim()) ||
          !["invalidated", "risk", "event"].includes(kind) || !dated(asOf) || Date.parse(asOf) > Date.now()) throw new Error();
      const key = dashboardQuoteSymbol(normalizeSymbol(symbol));
      const ambiguous = legacy && INDEX_399.exec(key);
      if (ambiguous) {
        if (watched.has(ambiguous[1]) || watched.has("sz" + ambiguous[1])) {
          warning = "旧版跟踪摘要无法区分指数和裸代码，已隐藏相关提醒，请重新生成摘要";
        }
        return [];
      }
      const saved = watched.get(key);
      return saved ? [{ symbol: saved, kind, summary, source, asOf }] : [];
    });
    return { expiresAt, items: matched, warning };
  } catch {
    return { items: [], warning: "无法读取跟踪摘要，请检查宿主输出" };
  }
}

export interface DashboardOptions {
  digestFile?: string;
  runPy: RunPy;
  watchlistFile: string;
  webDir: string;
  /** Start the resident background warmer (production). Tests drive `tick()` directly. */
  warm?: boolean;
  plugin?: PluginVersion;
}

type DashboardApi = (
  rest: string, method: string | undefined, query: URLSearchParams,
  readBody: (signal: AbortSignal) => Promise<string>, requestSignal?: AbortSignal,
) => Promise<{ status: number; value: unknown }>;

type DashboardHandler = ((req: IncomingMessage, res: ServerResponse) => Promise<void>) & {
  api: DashboardApi;
  tick: () => Promise<void>;
  settle: () => Promise<void>;
  dispose: () => void;
};

export function createDashboardHandler(options: DashboardOptions): DashboardHandler {
  const { runPy, watchlistFile, webDir, plugin } = options;
  // Slow reports must not take any of the three regional refresh slots or the short-query slot.
  const limiter = createPriorityLimiter(MAX_MARKET_JOBS);
  const research = createPriorityLimiter(MAX_PARALLEL_RESEARCH);
  // Allow one additional batch while cancelled inputs finish non-interruptible filesystem calls.
  const researchFiles = createPriorityLimiter(2 * MAX_PARALLEL_RESEARCH);
  const comparisonFiles = createPriorityLimiter(2 * MAX_MARKET_JOBS);
  // One user job can hold a file slot and a Python slot at the same time.
  let pendingRequests = 0;
  const pendingJobs = () => limiter.pendingRefreshes + pendingRequests;
  const slots = new Map<string, Slot>();
  const inflight = new Set<Promise<void>>();
  let viewedRegion: Region = "cn";
  let lastSeen = 0;
  let disposed = false;
  const abort = new AbortController();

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
    if (region === "fund" || region === "advisor") throw new HttpError(400, "该标的不支持个股财务分析");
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

  // Stop waiting at the API deadline. The limiter owns the underlying work until close or cleanup.
  function interactive<T>(queue: typeof limiter, signal: AbortSignal, work: () => Promise<T>) {
    pendingRequests++;
    return new Promise<T>((resolve, reject) => {
      signal.throwIfAborted();
      const cancel = () => reject(signal.reason);
      signal.addEventListener("abort", cancel, { once: true });
      queue.run(INTERACTIVE, work, signal).then(resolve, reject)
        .finally(() => signal.removeEventListener("abort", cancel));
    }).finally(() => { pendingRequests--; });
  }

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
    slot(`quote:${symbol}`).listedUntil = Date.now() + 30 * MINUTE;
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

  const py = async (script: string, args: string[], timeoutMs: number) => parseJson(await runPy(script, args, timeoutMs, abort.signal));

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

  const assetCache = new Map<string, { ino: bigint; mtimeNs: bigint; ctimeNs: bigint; size: bigint; mode: bigint; body: Buffer; etag: string }>();
  let watchlistCache: { ino: bigint; mtimeNs: bigint; ctimeNs: bigint; size: bigint; mode: bigint; symbols: string[] } | null = null;
  function cachedWatchlist(): string[] {
    let st;
    try {
      accessSync(watchlistFile, constants.R_OK);
      st = statSync(watchlistFile, { bigint: true });
    } catch (error) {
      watchlistCache = null;
      if ((error as { code?: string }).code === "ENOENT") return [];
      throw new HttpError(500, "无法读取自选股文件");
    }
    if (
      watchlistCache &&
      watchlistCache.ino === st.ino &&
      watchlistCache.mtimeNs === st.mtimeNs &&
      watchlistCache.ctimeNs === st.ctimeNs &&
      watchlistCache.size === st.size &&
      watchlistCache.mode === st.mode
    ) {
      return watchlistCache.symbols;
    }
    try {
      const symbols = readWatchlist(watchlistFile);
      watchlistCache = { ino: st.ino, mtimeNs: st.mtimeNs, ctimeNs: st.ctimeNs, size: st.size, mode: st.mode, symbols };
      return symbols;
    } catch (error) {
      watchlistCache = null;
      throw error;
    }
  }

  function currentSymbols(): string[] {
    try { return cachedWatchlist(); } catch { return []; }
  }

  /** Start every due job; resolves when the jobs started by this tick finish. */
  async function tick(): Promise<void> {
    if (disposed) return;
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
    if (!plugin?.latest || disposed || versionCheckRunning || (!force && Date.now() < nextVersionCheckAt)) return;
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

  function parseRegion(value: string | null): Region {
    const region = value ?? "cn";
    if (!(REGIONS as readonly string[]).includes(region)) throw new HttpError(400, "不支持的市场区域");
    return region as Region;
  }

  let timer: NodeJS.Timeout | undefined;
  if (options.warm) {
    kick();
    timer = setInterval(kick, TICK_MS);
    timer.unref();
  }

  const api: DashboardApi = async (rest, method, query, readBody, requestSignal) => {
    const signals = [abort.signal];
    if (requestSignal) signals.push(requestSignal);
    // Research allows 45 s in the browser. Other views share a 15 s budget including queue time.
    const deadline = rest === "/api/research" ? AbortSignal.timeout(42_000)
      : rest === "/api/comparison" || rest === "/api/fundamentals" || rest === "/api/calendar" ? AbortSignal.timeout(14_000) : undefined;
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
        const symbol = normalizeSymbol(query.get("symbol"));
        if (!cachedWatchlist().some(s => classShareKey(s) === classShareKey(symbol))) return reply(404, { error: "请先加入自选" });
        const code = researchSymbol(symbol);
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
        let selected = [symbol];
        if (view === "peers") {
          if (Object.keys(params).some(key => key !== "companies")) {
            return reply(400, { error: "基本面对比仅支持自选公司列表" });
          }
          const companies = params.companies;
          if (!Array.isArray(companies) || companies.length < 2 || companies.length > MAX_COMPARISON) {
            return reply(400, { error: "请选择 2 至 6 家公司" });
          }
          const symbols = companies.map(item => item?.symbol);
          const watched = new Set(cachedWatchlist().map(classShareKey));
          if (!symbols.includes(symbol) || symbols.some(s => typeof s !== "string" || !watched.has(classShareKey(s)) || !researchSymbol(s)) ||
              !distinctResearchSymbols(symbols)) {
            return reply(400, { error: "请选择不同的自选股票" });
          }
          selected = symbols;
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
      if (rest === "/api/fundamentals") {
        if (method !== "GET") return reply(405, { error: "Method not allowed" });
        const symbol = normalizeSymbol(query.get("symbol"));
        if (!cachedWatchlist().includes(symbol)) return reply(404, { error: "请先加入自选" });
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
        for (const entry of slots.values()) if (!entry.running) entry.force = true;
        kick();
        void checkLatest(true);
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
          const symbols = await updateWatchlist(watchlistFile, body.op, body.symbols, signal);
          watchlistCache = null;
          kick();
          return reply(200, { symbols });
        }
        return reply(405, { error: "Method not allowed" });
      }
      if (rest === "/api/comparison") {
        if (method !== "GET") return reply(405, { error: "Method not allowed" });
        const symbols = query.getAll("symbol");
        const watched = new Set(cachedWatchlist().map(classShareKey));
        if (symbols.length < 2 || symbols.length > MAX_COMPARISON || new Set(symbols).size !== symbols.length || symbols.some(s => !watched.has(s))) {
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

  const handler = (async (req: IncomingMessage, res: ServerResponse) => {
    try {
      const url = new URL(req.url ?? "/", "http://dashboard.local");
      if (url.pathname !== DASHBOARD_BASE && !url.pathname.startsWith(`${DASHBOARD_BASE}/`)) return sendJson(res, 404, { error: "Not found" });
      const rest = url.pathname.slice(DASHBOARD_BASE.length) || "/";
      if (rest.startsWith("/api/")) {
        assertApiAccess(req);
        const client = rest === "/api/research" || rest === "/api/comparison" || rest === "/api/fundamentals" || rest === "/api/calendar" ? new AbortController() : undefined;
        if (client) res.once("close", () => { if (!res.writableEnded) client.abort(); });
        const { status, value } = await api(rest, req.method, url.searchParams, signal => readBodyText(req, signal), client?.signal);
        if (!client?.signal.aborted) sendJson(res, status, value);
        return;
      }
      if (req.method !== "GET" && req.method !== "HEAD") return sendJson(res, 404, { error: "Not found" });

      const asset = STATIC_FILES.get(rest as "/" | "/app.js" | "/style.css");
      if (!asset) return sendJson(res, 404, { error: "Not found" });
      const [file, contentType] = asset;
      const assetPath = join(webDir, file);
      let entry = assetCache.get(file);
      try {
        accessSync(assetPath, constants.R_OK);
        const st = statSync(assetPath, { bigint: true });
        if (
          !entry ||
          entry.ino !== st.ino ||
          entry.mtimeNs !== st.mtimeNs ||
          entry.ctimeNs !== st.ctimeNs ||
          entry.size !== st.size ||
          entry.mode !== st.mode
        ) {
          const body = readFileSync(assetPath);
          const etag = `"${createHash("sha256").update(body).digest("base64url").slice(0, 16)}"`;
          entry = { ino: st.ino, mtimeNs: st.mtimeNs, ctimeNs: st.ctimeNs, size: st.size, mode: st.mode, body, etag };
          assetCache.set(file, entry);
        }
      } catch {
        assetCache.delete(file);
        return sendJson(res, 404, { error: "Not found" });
      }
      if (req.headers["if-none-match"] === entry.etag) {
        res.writeHead(304, { etag: entry.etag, "cache-control": "no-cache" });
        res.end();
        return;
      }
      res.writeHead(200, {
        "content-type": contentType,
        "content-length": entry.body.length,
        etag: entry.etag,
        "cache-control": "no-cache",
        "x-content-type-options": "nosniff",
      });
      res.end(req.method === "HEAD" ? undefined : entry.body);
    } catch (error) {
      if (error instanceof HttpError) return sendJson(res, error.status, { error: error.message });
      const message = error instanceof Error && !/[/\\]/.test(error.message) ? error.message : "仪表盘服务暂时不可用";
      return sendJson(res, 500, { error: message });
    }
  }) as DashboardHandler;
  handler.api = api;
  handler.tick = tick;
  handler.settle = settle;
  handler.dispose = () => {
    disposed = true;
    if (timer) clearInterval(timer);
    timer = undefined;
    limiter.clear();
    research.clear();
    researchFiles.clear();
    comparisonFiles.clear();
    abort.abort();
  };
  return handler;
}

interface WebServerContext extends Context {
  webServer: {
    register(route: {
      kind: "prefix";
      path: string;
      handler: (req: IncomingMessage, res: ServerResponse) => Promise<void>;
    }): () => void;
  };
}

export function installedPlugin(here: string): PluginVersion | undefined {
  // Version comes from dsh/package.json: next to this file in source, one level up from published dist/index.js.
  for (const file of [join(here, "package.json"), join(here, "..", "package.json")]) {
    try {
      const { name, version } = JSON.parse(readFileSync(file, "utf8")) as { name?: unknown; version?: unknown };
      if (typeof name === "string" && name.endsWith("dsh-stock-analysis") && typeof version === "string") {
        // A checkout or `add ./dsh` resolves to its real path; only registry installs live under node_modules.
        return { name, version, latest: /[/\\]node_modules[/\\]/.test(here) ? knownUpdate => npmLatest(name, version, knownUpdate) : undefined };
      }
    } catch { /* try the next layout */ }
  }
  return undefined;
}

async function npmLatest(name: string, installedVersion: string, knownUpdate: string | null): Promise<string | null> {
  const registry = (process.env.npm_config_registry || NPM_REGISTRY).replace(/\/+$/, "");
  const registries = registry === NPM_REGISTRY ? [registry, "https://registry.npmmirror.com"] : [registry];
  const path = `${name.replace("/", "%2f")}/latest`;
  for (const source of registries) {
    try {
      const res = await fetch(`${source}/${path}`, { signal: AbortSignal.timeout(8 * SECOND) });
      if (!res.ok) continue;
      const { version } = await res.json() as { version?: unknown };
      if (typeof version !== "string" || !RELEASE_VERSION.test(version)) continue;
      // A lagging mirror cannot disprove an update or confirm we are up to date.
      if (source !== registry && version !== knownUpdate && !isNewerVersion(version, knownUpdate ?? installedVersion)) continue;
      return version;
    } catch {
      // A failed request or invalid response can fall back to the next source.
    }
  }
  return null;
}

export function registerDashboard(
  ctx: Context,
  runPy: RunPy,
  createRunner?: () => { runPy: RunPy; dispose: () => void },
) {
  // Unit fixtures and headless profiles do not necessarily expose the Web carrier.
  if (typeof ctx.inject !== "function") return;
  const here = dirname(fileURLToPath(import.meta.url));
  // Published/dev bundle: dist/web next to dist/index.js; running dsh/index.ts from source uses the last build.
  const webDir = [join(here, "web"), join(here, "dist", "web")].find(dir => existsSync(join(dir, "app.js"))) ?? join(here, "web");
  const dataRoot = process.env.DSH_HOME || join(homedir(), ".dsh");
  const watchlistFile = process.env.STOCK_WATCHLIST_FILE || join(dataRoot, "stock-analysis", "watchlist.json");
  const plugin = installedPlugin(here);
  ctx.inject(["webServer"], nested => {
    const c = nested as WebServerContext;
    c.effect(() => {
      // Fresh worker pool per webServer activation so Cordis service restarts do not reuse a disposed pool.
      const runner = createRunner?.();
      const handler = createDashboardHandler({ runPy: runner?.runPy ?? runPy, watchlistFile, webDir, digestFile: process.env.STOCK_WATCHLIST_DIGEST_FILE, warm: true, plugin });
      const disposeRoute = c.webServer.register({ kind: "prefix", path: DASHBOARD_BASE, handler });
      return () => {
        handler.dispose();
        disposeRoute();
        runner?.dispose();
      };
    });
  });
}
