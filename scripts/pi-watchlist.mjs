import { homedir } from "node:os";
import { join } from "node:path";

export function piWatchlistFile() {
  return process.env.STOCK_WATCHLIST_FILE || join(homedir(), ".pi", "stock-analysis", "watchlist.json");
}
