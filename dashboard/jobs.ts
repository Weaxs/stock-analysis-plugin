import { MAX_PARALLEL_RESEARCH } from "./web/types.js";

export type RunPy = (script: string, args: string[], timeoutMs?: number, signal?: AbortSignal) => Promise<string>;

export const MAX_BODY = 16 * 1024;
const MAX_MARKET_JOBS = 4;
export const INTERACTIVE = -1;
export class HttpError extends Error {
  constructor(readonly status: number, message: string) {
    super(message);
  }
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

export function parseJson(raw: string): unknown {
  try { return JSON.parse(raw); } catch { return { error: "行情命令返回了无法解析的数据" }; }
}


export function createDashboardJobs() {
  // Slow reports must not take any of the three regional refresh slots or the short-query slot.
  const limiter = createPriorityLimiter(MAX_MARKET_JOBS);
  const research = createPriorityLimiter(MAX_PARALLEL_RESEARCH);
  // Allow one additional batch while cancelled inputs finish non-interruptible filesystem calls.
  const researchFiles = createPriorityLimiter(2 * MAX_PARALLEL_RESEARCH);
  const comparisonFiles = createPriorityLimiter(2 * MAX_MARKET_JOBS);
  // One user job can hold a file slot and a Python slot at the same time.
  let pendingRequests = 0;
  const pendingJobs = () => limiter.pendingRefreshes + pendingRequests;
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


  function dispose() {
    limiter.clear();
    research.clear();
    researchFiles.clear();
    comparisonFiles.clear();
  }

  return { limiter, research, researchFiles, comparisonFiles, pendingJobs, interactive, dispose };
}
export type DashboardJobs = ReturnType<typeof createDashboardJobs>;
