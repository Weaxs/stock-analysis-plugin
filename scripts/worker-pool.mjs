import * as cp from "node:child_process";
import { createHash } from "node:crypto";
import { existsSync } from "node:fs";
import { join } from "node:path";
import { cliJson, failureMessage } from "./cli-json.mjs";
import { commandTimeout } from "./cli-timeout.mjs";
import { terminateTree, trackChild } from "./exec-process.mjs";

const MAX_LINE_BYTES = 32 * 1024 * 1024;
const sharedPools = new Map();

function envFingerprint() {
  const hash = createHash("sha256");
  for (const key of Object.keys(process.env).sort()) {
    hash.update(key);
    hash.update("=");
    hash.update(process.env[key] ?? "");
    hash.update("\0");
  }
  return hash.digest("hex");
}

function setProcRef(proc, ref) {
  const fn = ref ? "ref" : "unref";
  proc[fn]?.();
  proc.stdin?.[fn]?.();
  proc.stdout?.[fn]?.();
}

/**
 * Warm persistent Python worker pool over tools/_worker.py NDJSON.
 * Amortizes Python + pandas cold-start across hosts (dsh, Pi, Pi Roam, OpenClaw)
 * and optionally bounds concurrent Python executions via `maxConcurrent`.
 */
export class PythonWorkerPool {
  /**
   * @param {{
   *   pythonBin: () => string,
   *   toolsDir: string,
   *   fallback: (script: string, args: string[], timeoutMs?: number, signal?: AbortSignal) => Promise<string>,
   *   maxIdle?: number,
   *   maxConcurrent?: number,
   * }} opts
   */
  constructor(opts) {
    this.opts = opts;
    this.idle = [];
    this.active = new Set();
    this.fallbackActive = 0;
    this.maxIdle = opts.maxIdle ?? 4;
    this.maxConcurrent = opts.maxConcurrent ?? Infinity;
    this.inFlight = 0;
    this.waiters = [];
    this.disposed = false;
  }

  canPool() {
    if (this.disposed || process.env.STOCK_DSH_NO_POOL === "1" || process.env.STOCK_NO_POOL === "1") return false;
    return existsSync(join(this.opts.toolsDir, "_worker.py"));
  }

  enqueueSlot(signal) {
    return new Promise((resolve, reject) => {
      const cleanup = () => signal?.removeEventListener("abort", onAbort);
      const entry = {
        grant: () => {
          cleanup();
          resolve();
        },
        cancel: () => {
          cleanup();
          reject(Object.assign(new Error("The operation was aborted"), { name: "AbortError" }));
        },
      };
      const onAbort = () => {
        const idx = this.waiters.indexOf(entry);
        if (idx >= 0) this.waiters.splice(idx, 1);
        entry.cancel();
      };
      signal?.addEventListener("abort", onAbort, { once: true });
      this.waiters.push(entry);
    });
  }

  releaseSlot() {
    if (this.disposed) {
      this.inFlight = Math.max(0, this.inFlight - 1);
      return;
    }
    const next = this.waiters.shift();
    if (next) next.grant();
    else this.inFlight = Math.max(0, this.inFlight - 1);
  }

  acquireWorker() {
    const envKey = envFingerprint();
    while (this.idle.length > 0) {
      const slot = this.idle.pop();
      if (slot.envKey === envKey && slot.proc.exitCode === null && !slot.proc.killed && slot.proc.stdin?.writable) {
        return slot;
      }
      this.discard(slot);
    }
    const proc = cp.spawn(this.opts.pythonBin(), [join(this.opts.toolsDir, "_worker.py")], {
      detached: process.platform !== "win32",
      stdio: ["pipe", "pipe", "ignore"],
      windowsHide: true,
    });
    trackChild(proc);
    proc.stdin?.on("error", () => { /* EPIPE handled by close/error settlement */ });
    setProcRef(proc, false);
    return { proc, buffer: Buffer.alloc(0), envKey };
  }

  trimIdle() {
    const allowedIdle = Math.max(0, this.maxIdle - this.active.size - this.fallbackActive);
    while (this.idle.length > allowedIdle) this.discard(this.idle.shift());
  }

  releaseWorker(slot) {
    if (this.disposed || slot.proc.exitCode !== null || slot.proc.killed || !slot.proc.stdin?.writable) {
      this.discard(slot);
      return;
    }
    if (this.idle.length + this.active.size + this.fallbackActive >= this.maxIdle) {
      this.discard(slot);
      return;
    }
    setProcRef(slot.proc, false);
    this.idle.push(slot);
  }

  discard(slot) {
    try { slot.proc.stdin?.end(); } catch { /* already closed */ }
    if (slot.proc.exitCode === null && slot.proc.signalCode === null) terminateTree(slot.proc);
  }

  /**
   * @param {string} script
   * @param {string[]} args
   * @param {number} [timeoutMs]
   * @param {AbortSignal} [signal]
   * @returns {Promise<string>}
   */
  run(script, args, timeoutMs, signal) {
    if (this.disposed || signal?.aborted) {
      return Promise.resolve(cliJson("", failureMessage({ name: "AbortError" })));
    }
    if (this.inFlight < this.maxConcurrent) {
      this.inFlight += 1;
      return this.runAcquired(script, args, timeoutMs, signal, () => this.releaseSlot());
    }
    return this.enqueueSlot(signal).then(
      () => this.runAcquired(script, args, timeoutMs, signal, () => this.releaseSlot()),
      () => cliJson("", failureMessage({ name: "AbortError" })),
    );
  }

  async runAcquired(script, args, timeoutMs, signal, releaseSlot) {
    let slotReleased = false;
    const releaseSlotOnce = () => {
      if (slotReleased) return;
      slotReleased = true;
      releaseSlot();
    };
    if (this.disposed || signal?.aborted) {
      releaseSlotOnce();
      return cliJson("", failureMessage({ name: "AbortError" }));
    }
    if (!this.canPool()) {
      this.fallbackActive += 1;
      this.trimIdle();
      try {
        return await this.opts.fallback(script, args, timeoutMs, signal);
      } finally {
        this.fallbackActive -= 1;
        releaseSlotOnce();
      }
    }
    let slot;
    try {
      slot = this.acquireWorker();
    } catch (error) {
      releaseSlotOnce();
      throw error;
    }
    const { proc } = slot;
    setProcRef(proc, true);
    this.active.add(proc);
    const budget = timeoutMs ?? commandTimeout(join(this.opts.toolsDir, script), args);

    return new Promise(resolve => {
      let settled = false;
      let stopping;

      const cleanupListeners = () => {
        if (timer) clearTimeout(timer);
        signal?.removeEventListener("abort", onAbort);
        proc.stdout?.off("data", onData);
        proc.off("close", onClose);
        proc.off("error", onError);
      };

      const settle = (output, reuse) => {
        if (settled) return;
        settled = true;
        cleanupListeners();
        if (reuse) {
          this.active.delete(proc);
          this.releaseWorker(slot);
          releaseSlotOnce();
        } else if (proc.exitCode === null && proc.signalCode === null) {
          // Keep the concurrency slot occupied until the retiring worker finishes exiting.
          const finishRetire = () => {
            proc.off("close", finishRetire);
            proc.off("error", finishRetire);
            this.active.delete(proc);
            releaseSlotOnce();
          };
          proc.once("close", finishRetire);
          proc.once("error", finishRetire);
          if (!stopping) this.discard(slot);
        } else {
          this.active.delete(proc);
          if (!stopping) this.discard(slot);
          releaseSlotOnce();
        }
        resolve(output);
      };

      // Termination may be asynchronous. Keep the worker active until close, and
      // ignore any late response from the command while the process is exiting.
      const stop = (message) => {
        if (settled || stopping) return;
        stopping = message;
        this.discard(slot);
      };
      const onAbort = () => stop(failureMessage({ name: "AbortError" }));
      signal?.addEventListener("abort", onAbort, { once: true });

      const timer = budget > 0 ? setTimeout(() => stop(failureMessage({ killed: true })), budget) : null;
      timer?.unref();

      const onData = (chunk) => {
        if (stopping) return;
        slot.buffer = slot.buffer.length ? Buffer.concat([slot.buffer, chunk]) : chunk;
        if (slot.buffer.length > MAX_LINE_BYTES) {
          settle(cliJson("", failureMessage({ code: "ERR_CHILD_PROCESS_STDIO_MAXBUFFER", killed: true })), false);
          return;
        }
        const nl = slot.buffer.indexOf(0x0a);
        if (nl === -1) return;
        const line = slot.buffer.subarray(0, nl).toString("utf8");
        slot.buffer = nl + 1 < slot.buffer.length ? slot.buffer.subarray(nl + 1) : Buffer.alloc(0);
        try {
          const parsed = JSON.parse(line);
          const code = typeof parsed.returncode === "number" ? parsed.returncode : 1;
          const stdout = typeof parsed.stdout === "string" ? parsed.stdout : "";
          const reuse = !parsed.retire;
          const failure = code !== 0 ? failureMessage({ code }) : undefined;
          settle(cliJson(stdout, failure), reuse);
        } catch {
          settle(cliJson("", "Python command returned non-JSON output"), false);
        }
      };

      const onClose = (code) => {
        settle(cliJson("", stopping ?? failureMessage({ code: code ?? 1 })), false);
      };

      const onError = () => {
        settle(cliJson("", stopping ?? failureMessage({ code: 1 })), false);
      };

      proc.stdout?.on("data", onData);
      proc.once("close", onClose);
      proc.once("error", onError);

      try {
        proc.stdin?.write(`${JSON.stringify({ script, argv: args.map(String) })}\n`);
      } catch {
        settle(cliJson("", failureMessage({ code: 1 })), false);
      }
    });
  }

  dispose() {
    this.disposed = true;
    const queued = this.waiters.splice(0);
    for (const entry of queued) entry.cancel();
    while (this.idle.length > 0) this.discard(this.idle.pop());
    for (const proc of [...this.active]) terminateTree(proc);
    this.active.clear();
  }
}

/**
 * Reuse one pool per (host, toolsDir, pythonBin) across plugin reloads so re-registration
 * in hosts without a teardown hook cannot strand idle Python workers.
 * @param {string} key
 * @param {{
 *   pythonBin: () => string,
 *   toolsDir: string,
 *   fallback: (script: string, args: string[], timeoutMs?: number, signal?: AbortSignal) => Promise<string>,
 *   maxIdle?: number,
 *   maxConcurrent?: number,
 * }} opts
 * @returns {PythonWorkerPool}
 */
export function sharedWorkerPool(key, opts) {
  let pool = sharedPools.get(key);
  if (!pool || pool.disposed) {
    pool = new PythonWorkerPool(opts);
    sharedPools.set(key, pool);
  }
  return pool;
}
