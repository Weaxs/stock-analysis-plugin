import { accessSync, constants, existsSync, readFileSync, statSync } from "node:fs";
import { homedir } from "node:os";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { createHash } from "node:crypto";
import type { IncomingMessage, ServerResponse } from "node:http";
import type { Context } from "@deepseek-ai/cordis";

import { createDashboard, type DashboardOptions as SharedOptions } from "../dashboard/handler.js";
import { MAX_BODY, HttpError, type RunPy } from "../dashboard/jobs.js";
import { RELEASE_VERSION, isNewerVersion, type PluginVersion } from "../dashboard/snapshot.js";

export type { RunPy } from "../dashboard/jobs.js";
export { dashboardQuoteSymbol, normalizeWatchlist, readWatchlist, writeWatchlist, updateWatchlist } from "../dashboard/watchlist-store.js";
export { INDEX_SYMBOLS, REGIONS, symbolRegion, isNewerVersion, type Region, type PluginVersion } from "../dashboard/snapshot.js";

export const DASHBOARD_BASE = "/stock-analysis";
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

export interface DashboardOptions extends SharedOptions {
  webDir: string;
}

export function createDashboardHandler({ webDir, ...options }: DashboardOptions) {
  const dashboard = createDashboard(options);
  const assetCache = new Map<string, { ino: bigint; mtimeNs: bigint; ctimeNs: bigint; size: bigint; mode: bigint; body: Buffer; etag: string }>();
  async function handler(req: IncomingMessage, res: ServerResponse) {
    try {
      const url = new URL(req.url ?? "/", "http://dashboard.local");
      if (url.pathname !== DASHBOARD_BASE && !url.pathname.startsWith(`${DASHBOARD_BASE}/`)) return sendJson(res, 404, { error: "Not found" });
      const rest = url.pathname.slice(DASHBOARD_BASE.length) || "/";
      if (rest.startsWith("/api/")) {
        assertApiAccess(req);
        const client = rest === "/api/research" || rest === "/api/comparison" || rest === "/api/fundamentals" || rest === "/api/calendar" ? new AbortController() : undefined;
        if (client) res.once("close", () => { if (!res.writableEnded) client.abort(); });
        const { status, value } = await dashboard.api(rest, req.method, url.searchParams, signal => readBodyText(req, signal), client?.signal);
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
  }

  return Object.assign(handler, dashboard);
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
