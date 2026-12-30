import type { Region, Snapshot } from "./types.js";

export function createSnapshotPoller(
  region: () => Region,
  fetchSnapshot: (region: Region) => Promise<Snapshot>,
  apply: (snapshot: Snapshot) => void,
  onError: (error: unknown) => void,
) {
  let timer: ReturnType<typeof setTimeout> | undefined;
  let inflight = false;
  let dirty = false;
  let delay = 15_000;

  async function poll(): Promise<void> {
    clearTimeout(timer);
    // A watchlist edit or region switch queues one follow-up snapshot.
    if (inflight) {
      dirty = true;
      return;
    }
    inflight = true;
    dirty = false;
    const requested = region();
    try {
      const snapshot = await fetchSnapshot(requested);
      if (requested === region()) {
        delay = snapshot.pending > 0 ? 5_000 : 15_000;
        apply(snapshot);
      }
    } catch (error) {
      if (requested === region()) onError(error);
    } finally {
      inflight = false;
      if (dirty || requested !== region()) void poll();
      else if (document.visibilityState === "visible") timer = setTimeout(poll, delay);
    }
  }

  return { poll, pause: () => clearTimeout(timer) };
}
