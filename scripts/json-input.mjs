import { mkdtemp, writeFile, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";

// mkdtemp and rm cannot be interrupted. Let a cancelled caller release its slot
// while the file operation finishes and its finally block cleans up.
export async function withJsonInput(input, execute, signal) {
  if (!signal) return runWithFile(input, execute);
  signal.throwIfAborted();
  return new Promise((resolve, reject) => {
    const abort = () => reject(signal.reason);
    signal.addEventListener("abort", abort, { once: true });
    runWithFile(input, execute, signal).then(resolve, reject)
      .finally(() => signal.removeEventListener("abort", abort));
  });
}

// Large reports/K-lines exceed Windows argv limits. Remove transport files even on failure.
async function runWithFile(input, execute, signal) {
  let directory;
  let result;
  try {
    directory = await mkdtemp(join(tmpdir(), "stock-analysis-"));
    signal?.throwIfAborted();
    const path = join(directory, "input.json");
    await writeFile(path, JSON.stringify(input), { encoding: "utf8", mode: 0o600, signal });
    signal?.throwIfAborted();
    result = await execute(path);
  } catch {
    result = JSON.stringify({ error: "Analysis command failed; check input and interpreter/dependencies" });
  } finally {
    if (directory) {
      try {
        await rm(directory, { recursive: true, force: true });
      } catch {
        result = JSON.stringify({ error: "Could not remove temporary analysis input" });
      }
    }
  }
  return result;
}
