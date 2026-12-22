import { cliJson, failureMessage } from "../scripts/cli-json.mjs";
import { commandTimeout } from "../scripts/cli-timeout.mjs";
import { execFileTree } from "../scripts/exec-process.mjs";

type Executor = (bin: string, argv: string[], timeoutMs?: number, signal?: AbortSignal) => Promise<string>;

export const executePython: Executor = async (bin, argv, timeoutMs, signal) => {
  try {
    const stdout = await execFileTree(bin, argv, { timeoutMs: timeoutMs ?? commandTimeout(argv[0], argv.slice(1)), signal });
    return cliJson(stdout);
  } catch (error) {
    // stderr and command arguments are never surfaced.
    const failed = error as { stdout?: string; code?: unknown; killed?: boolean };
    return cliJson(failed.stdout ?? "", failureMessage(failed));
  }
};
