import * as cp from "node:child_process";
import { existsSync } from "node:fs";
import { join } from "node:path";
import { cliJson, failureMessage } from "../scripts/cli-json.mjs";
import { commandTimeout } from "../scripts/cli-timeout.mjs";
import { terminateTree, trackChild } from "../scripts/exec-process.mjs";

const UNPOOLED_SUBCOMMANDS = new Set(["quotes", "klines"]);
const MAX_LINE_BYTES = 32 * 1024 * 1024;

function setProcRef(proc: cp.ChildProcess, ref: boolean) {
  const fn = ref ? "ref" : "unref";
  proc[fn]?.();
  (proc.stdin as unknown as { ref?: () => void; unref?: () => void } | null)?.[fn]?.();
  (proc.stdout as unknown as { ref?: () => void; unref?: () => void } | null)?.[fn]?.();
}

interface WorkerSlot {
  proc: cp.ChildProcess;
  buffer: Buffer;
}

export interface DashboardPoolOptions {
  pythonBin: () => string;
  toolsDir: string;
  fallback: (script: string, args: string[], timeoutMs?: number, signal?: AbortSignal) => Promise<string>;
  maxIdle?: number;
}

/**
 * Warm persistent Python worker pool for dsh dashboard polling.
 * Reuses tools/_worker.py over NDJSON to avoid Python + pandas cold-start every 10s tick.
 */
export class PythonWorkerPool {
  private readonly idle: WorkerSlot[] = [];
  private readonly active = new Set<cp.ChildProcess>();
  private fallbackActive = 0;
  private readonly maxIdle: number;
  private disposed = false;

  constructor(private readonly opts: DashboardPoolOptions) {
    this.maxIdle = opts.maxIdle ?? 4;
  }

  private canPool(script: string, args: string[]): boolean {
    if (this.disposed || process.env.STOCK_DSH_NO_POOL === "1") return false;
    if (!existsSync(join(this.opts.toolsDir, "_worker.py"))) return false;
    // `stock_data.py quotes` and `klines` call os._exit(0) after flushing stdout.
    if (script === "stock_data.py" && args.length > 0 && UNPOOLED_SUBCOMMANDS.has(args[0])) return false;
    return true;
  }

  private acquire(): WorkerSlot {
    while (this.idle.length > 0) {
      const slot = this.idle.pop()!;
      if (slot.proc.exitCode === null && !slot.proc.killed && slot.proc.stdin?.writable) {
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
    return { proc, buffer: Buffer.alloc(0) };
  }

  private trimIdle() {
    const allowedIdle = Math.max(0, this.maxIdle - this.active.size - this.fallbackActive);
    while (this.idle.length > allowedIdle) this.discard(this.idle.shift()!);
  }

  private release(slot: WorkerSlot) {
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

  private discard(slot: WorkerSlot) {
    try { slot.proc.stdin?.end(); } catch { /* already closed */ }
    if (slot.proc.exitCode === null && slot.proc.signalCode === null) terminateTree(slot.proc);
  }

  async run(script: string, args: string[], timeoutMs?: number, signal?: AbortSignal): Promise<string> {
    if (!this.canPool(script, args)) {
      this.fallbackActive += 1;
      this.trimIdle();
      try {
        return await this.opts.fallback(script, args, timeoutMs, signal);
      } finally {
        this.fallbackActive -= 1;
      }
    }
    if (signal?.aborted) {
      return cliJson("", failureMessage({ name: "AbortError" }));
    }
    const slot = this.acquire();
    const { proc } = slot;
    setProcRef(proc, true);
    this.active.add(proc);
    const budget = timeoutMs ?? commandTimeout(join(this.opts.toolsDir, script), args);

    return new Promise<string>(resolve => {
      let settled = false;
      let stopping: string | undefined;

      const cleanupListeners = () => {
        if (timer) clearTimeout(timer);
        signal?.removeEventListener("abort", onAbort);
        proc.stdout?.off("data", onData);
        proc.off("close", onClose);
        proc.off("error", onError);
        this.active.delete(proc);
      };

      const settle = (output: string, reuse: boolean) => {
        if (settled) return;
        settled = true;
        cleanupListeners();
        if (reuse) this.release(slot);
        else if (!stopping) this.discard(slot);
        resolve(output);
      };

      // Termination may be asynchronous. Keep the worker active until close, and
      // ignore any late response from the command while the process is exiting.
      const stop = (message: string) => {
        if (settled || stopping) return;
        stopping = message;
        this.discard(slot);
      };
      const onAbort = () => stop(failureMessage({ name: "AbortError" }));
      signal?.addEventListener("abort", onAbort, { once: true });

      const timer = budget > 0 ? setTimeout(() => stop(failureMessage({ killed: true })), budget) : null;
      timer?.unref();

      const onData = (chunk: Buffer) => {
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
          const parsed = JSON.parse(line) as { returncode?: number; stdout?: string; retire?: boolean };
          const code = typeof parsed.returncode === "number" ? parsed.returncode : 1;
          const stdout = typeof parsed.stdout === "string" ? parsed.stdout : "";
          const reuse = !parsed.retire;
          const failure = code !== 0 ? failureMessage({ code }) : undefined;
          settle(cliJson(stdout, failure), reuse);
        } catch {
          settle(cliJson("", "Python command returned non-JSON output"), false);
        }
      };

      const onClose = (code: number | null) => {
        settle(cliJson("", stopping ?? failureMessage({ code: code ?? 1 })), false);
      };

      const onError = () => {
        if (!stopping) settle(cliJson("", failureMessage({ code: 1 })), false);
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
    while (this.idle.length > 0) this.discard(this.idle.pop()!);
    for (const proc of [...this.active]) terminateTree(proc);
    this.active.clear();
  }
}
