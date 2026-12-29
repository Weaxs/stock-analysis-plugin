import { accessSync, constants, existsSync, mkdirSync, readdirSync, readFileSync, renameSync, rmdirSync, rmSync, statSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { randomUUID } from "node:crypto";
import { classShareKey, defaultCnSymbol } from "./web/types.js";
import { HttpError } from "./dashboard-jobs.js";

const MAX_WATCHLIST = 30;

export function normalizeSymbol(value: unknown): string {
  if (typeof value !== "string") throw new HttpError(400, "股票代码必须是字符串");
  const upper = value.trim().toUpperCase();
  if (!/^[A-Z0-9][A-Z0-9.-]{0,31}$/.test(upper)) throw new HttpError(400, "股票代码格式不正确");
  return /^(?:SH|SZ|BJ)\d{6}$/.test(upper) ? upper.toLowerCase() : upper;
}

export function watchlistLookup(symbols: string[]) {
  const saved = new Map(symbols.map(s => [dashboardQuoteSymbol(s), s]));
  return (symbol: unknown) => typeof symbol === "string" ? saved.get(dashboardQuoteSymbol(symbol)) : undefined;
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

export function dashboardQuoteSymbol(symbol: string): string {
  if (/^\d{1,5}\.HK$/.test(symbol)) return symbol.slice(0, -3).padStart(5, "0") + ".HK";
  // A bare 399xxx uses stock history, while sz399xxx explicitly requests index history.
  if (!/^\d{6}$/.test(symbol) || INDEX_399.test(symbol)) return classShareKey(symbol);
  return defaultCnSymbol(symbol);
}

// Only the host writes research state. Expose the dated, public summary of watched symbols.
export function readDigest(file: string, symbols: string[]): import("./web/types.js").WatchDigest {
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


export function createWatchlistStore(watchlistFile: string) {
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


  async function update(op: string, input: unknown, signal: AbortSignal) {
    const symbols = await updateWatchlist(watchlistFile, op, input, signal);
    watchlistCache = null;
    return symbols;
  }

  return { read: cachedWatchlist, update };
}
