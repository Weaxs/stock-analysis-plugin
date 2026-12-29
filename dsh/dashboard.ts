import { accessSync, constants, existsSync, readFileSync, statSync } from "node:fs";
import { homedir } from "node:os";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { createHash } from "node:crypto";
import type { IncomingMessage, ServerResponse } from "node:http";
import type { Context } from "@deepseek-ai/cordis";

import { cleanWarnings, loadFundamentals } from "./fundamentals.js";
import { MAX_COMPARISON, hasComparableTrend } from "./web/types.js";
import { createWatchlistStore, normalizeSymbol, watchlistLookup } from "./watchlist-store.js";
import { RELEASE_VERSION, createSnapshot, REGIONS, symbolRegion, isNewerVersion, type Region, type PluginVersion } from "./snapshot.js";
import { MAX_BODY, createDashboardJobs, HttpError, parseJson } from "./dashboard-jobs.js";
import { createResearch } from "./research.js";

export { dashboardQuoteSymbol, normalizeWatchlist, readWatchlist, writeWatchlist, updateWatchlist } from "./watchlist-store.js";
export { INDEX_SYMBOLS, REGIONS, symbolRegion, isNewerVersion, type Region, type PluginVersion } from "./snapshot.js";

export const DASHBOARD_BASE = "/stock-analysis";
export type RunPy = (script: string, args: string[], timeoutMs?: number, signal?: AbortSignal) => Promise<string>;

const STATIC_FILES = new Map([
  ["/", ["index.html", "text/html; charset=utf-8"]],
  ["/app.js", ["app.js", "text/javascript; charset=utf-8"]],
  ["/style.css", ["style.css", "text/css; charset=utf-8"]],
] as const);
const SECOND = 1000;
const NPM_REGISTRY = "https://registry.npmjs.org";
function assertApiAccess(req: IncomingMessage) {
  let hostname = "";
  try { hostname = new URL(`http://${req.headers.host}`).hostname.replace(/^\[|\]$/g, "").split("%")[0]; } catch { /* rejected below */ }
  if (!["127.0.0.1", "localhost", "::1"].includes(hostname)) throw new HttpError(403, "只允许本机访问仪表盘 API");
  const site = req.headers["sec-fetch-site"];
  if (site && !["same-origin", "none"].includes(site)) throw new HttpError(403, "只允许同源页面访问仪表盘 API");
  const origin = req.headers.origin;
  if (origin && origin.replace(/^https?:\/\//, "") !== req.headers.host) throw new HttpError(403, "只允许同源页面访问仪表盘 API");
}

function sendJson(res: ServerResponse, status: number, value: unknown) {
  res.writeHead(status, { "content-type": "application/json; charset=utf-8", "cache-control": "no-store" });
  res.end(JSON.stringify(value));
}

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
  const { runPy, watchlistFile, webDir } = options;
  const abort = new AbortController();
  const store = createWatchlistStore(watchlistFile);
  const cachedWatchlist = store.read;
  const jobs = createDashboardJobs();
  const { limiter, pendingJobs, interactive } = jobs;
  const market = createSnapshot(options, cachedWatchlist, jobs, abort.signal);
  const { snapshot, tick, settle, kick, watchItem, needsListingCheck, rejectKnownFund } = market;
  const { analyze, runAnalysis, checkListing, searchListings } = createResearch(runPy, cachedWatchlist, market, jobs);
  const assetCache = new Map<string, { ino: bigint; mtimeNs: bigint; ctimeNs: bigint; size: bigint; mode: bigint; body: Buffer; etag: string }>();
  function parseRegion(value: string | null): Region {
    const region = value ?? "cn";
    if (!(REGIONS as readonly string[]).includes(region)) throw new HttpError(400, "不支持的市场区域");
    return region as Region;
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
        return await analyze(query, readBody, signal);
      }
      if (rest === "/api/fundamentals") {
        if (method !== "GET") return reply(405, { error: "Method not allowed" });
        const symbol = watchlistLookup(cachedWatchlist())(normalizeSymbol(query.get("symbol")));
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
    market.dispose();
    jobs.dispose();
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
