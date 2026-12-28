import { realpathSync } from "node:fs";
import { piWatchlistFile } from "../../scripts/pi-watchlist.mjs";
import { join, resolve } from "node:path";
import { pluginFile } from "@earendil-works/chord/plugins";
import { defineFacet, untilAborted } from "@earendil-works/pi-roam/v1";
import { admitOwner } from "@earendil-works/pi-roam/v1/server";
import { createDashboardHandler } from "../../dsh/dashboard.ts";
import { resolvePython } from "../../scripts/venv-python.mjs";
import { PythonWorkerPool } from "../../scripts/worker-pool.mjs";
import { executePython } from "../../dsh/executor.ts";
import { Market } from "./plugin.ts";

// Both installed and checkout builds live under pi/roam/dist.
const ROOT = resolve(realpathSync(pluginFile(".")), "../../..");

export default defineFacet(host => {
  host.serve(Market, (_params, _principal, _admitted, self) => {
    const toolsDir = join(ROOT, "tools");
    const pythonBin = () => resolvePython(ROOT);
    const fallback = (script: string, args: string[], timeoutMs?: number, signal?: AbortSignal) =>
      executePython(pythonBin(), [join(toolsDir, script), ...args], timeoutMs, signal);
    const pool = new PythonWorkerPool({ pythonBin, toolsDir, fallback });
    const dashboard = createDashboardHandler({
      webDir: ROOT,
      watchlistFile: piWatchlistFile(),
      runPy: (script, args, timeoutMs, signal) => pool.run(script, args, timeoutMs, signal),
    });
    self.onLive(ctx => untilAborted(ctx).finally(() => {
      dashboard.dispose();
      pool.dispose();
    }));
    return {
      async request({ path, method, body }, ctx) {
        const url = new URL(path, "https://dashboard.local/");
        const result = await dashboard.api(url.pathname, method, url.searchParams, async () => body, ctx.abortSignal);
        return JSON.stringify(result);
      },
    };
  }, { admit: admitOwner, untraced: true });
});
