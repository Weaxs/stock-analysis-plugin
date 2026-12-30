export type Region = "cn" | "hk" | "us" | "jp" | "kr" | "tw";
export type WatchRegion = Region | "fund" | "advisor";
export const MAX_COMPARISON = 6;
export const MAX_PARALLEL_RESEARCH = 2;

/** Match _stock_codes._cn_code when a provider receives a bare A-share code. */
export function defaultCnSymbol(code: string): string {
  if (/^(?:43|81|82|83|87|88|92)/.test(code)) return `bj${code}`;
  return `${/^[569]/.test(code) ? "sh" : "sz"}${code}`;
}

export function hkListing(symbol: string): string | null {
  const match = /^0*([0-9]{1,5})\.HK$/i.exec(symbol);
  return match ? match[1].padStart(5, "0") + ".HK" : null;
}

/** Only strip an exchange prefix when the provider will infer the same listing. */
export function fundamentalSymbol(symbol: string, quote?: Quote | null): string | null {
  // Match tools/_stock_codes.py before the first exchange quote arrives.
  if (/^(?:sh|sz)?(?:51|52|56|58|15|16|18)\d{4}$/.test(symbol) || symbol.startsWith("^")) return null;
  if (quote?.is_etf || (quote?.name && quote.name !== symbol && /(?:^|[^a-z])(?:ETF|LOF|ETN)(?![a-z])/i.test(quote.name))) return null;
  if (/^(?:(?:sh000|sz399)\d{3}|TIAA\d{6})$/.test(symbol)) return null;
  if (!/^(?:sh|sz|bj)\d{6}$/.test(symbol)) return hkListing(symbol) ?? symbol;
  const code = symbol.slice(2);
  return defaultCnSymbol(code) === symbol ? code : null;
}

export function researchSymbol(symbol: string): string | null {
  const code = fundamentalSymbol(symbol);
  return code && /^(?:\d{6}|\d{5}\.HK|[A-Z][A-Z0-9-]*(?:\.[ABC])?)$/.test(code) ? code : null;
}

export function listingKey(symbol: string): string {
  return hkListing(symbol) ?? symbol.replace(/^([A-Z][A-Z0-9-]*)\.([ABC])$/, "$1-$2");
}

export function distinctResearchSymbols(symbols: string[]): boolean {
  return new Set(symbols.map(listingKey)).size === symbols.length;
}

export type Numeric = number | string | null | undefined;
export type Direction = "up" | "down" | "flat";
export type SortKey = "order" | "price" | "change_pct" | "change" | "turnover" | "trend" | "d5" | "d10" | "d20";

export interface Quote {
  is_etf?: boolean;
  symbol?: string;
  name?: string;
  price?: Numeric;
  open?: Numeric;
  nav?: Numeric;
  nav_date?: string;
  advisor_org?: string;
  change?: Numeric;
  change_pct?: Numeric;
  high?: Numeric;
  low?: Numeric;
  prev_close?: Numeric;
  turnover?: Numeric;
  source?: string;
  as_of?: string;
  data_as_of?: string;
  stale?: boolean;
}

export interface TrendRow {
  date: string;
  close: Numeric;
}

export interface Phase {
  phase?: string;
  phase_label?: string;
  local_time?: string;
  timezone?: string;
  sessions?: unknown;
}

export interface Slot<T> {
  value: T | null;
  error: string | null;
  updatedAt: string | null;
  loading: boolean;
}

export interface WatchItem {
  symbol: string;
  region: WatchRegion;
  quote: Quote | null;
  quoteError: string | null;
  quoteLoading: boolean;
  trend: TrendRow[] | null;
  trendError: string | null;
}

// The server can check a bare code against the stock directory even if quotes are down.
export function supportsFundamentals({ symbol, region, quote }: Pick<WatchItem, "symbol" | "region" | "quote">): boolean {
  return region !== "fund" && region !== "advisor" && !!fundamentalSymbol(symbol, quote);
}

export function hasCurrentQuote(item: WatchItem): item is WatchItem & { quote: Quote } {
  return !!item.quote && !item.quoteLoading && !item.quoteError && !item.quote.stale;
}

export function hasComparableTrend(item: { region: WatchRegion; trend: unknown; trendError: unknown; quoteError: unknown }):
  item is typeof item & { trend: TrendRow[] } {
  return !item.trendError && !(item.region === "fund" && item.quoteError)
    && Array.isArray(item.trend) && item.trend.length >= 2;
}

export interface IndexRow {
  region: Region;
  code: string;
  quote: Quote | null;
  error: string | null;
  loading: boolean;
  updatedAt?: string | null;
  trend: TrendRow[] | null;
}

export interface Stats {
  trade_date?: string | null;
  up_count?: Numeric;
  down_count?: Numeric;
  flat_count?: Numeric;
  limit_up_count?: Numeric;
  limit_down_count?: Numeric;
  median_change_pct?: Numeric;
  total_turnover?: Numeric;
  total_stocks?: Numeric;
}

export interface Sector {
  name: string;
  change_pct?: Numeric;
  leading_stock?: string;
  leading_change_pct?: Numeric;
}

export interface WatchDigest {
  expiresAt?: string;
  items: Array<{ symbol: string; kind: "invalidated" | "risk" | "event"; summary: string; source: string; asOf: string }>;
  warning?: string;
}

export interface Snapshot {
  digest?: WatchDigest;
  watchlist: WatchItem[];
  ribbon: IndexRow[];
  phases: Partial<Record<Region, Phase | null>>;
  market: { region: Region; indices: IndexRow[] };
  stats: Partial<Record<Region, Slot<Stats>>>;
  sectors: Slot<{ top: Sector[]; bottom: Sector[] }>;
  pending: number;
  plugin?: { name: string; version: string; latest: string | null } | null;
  fetchedAt: string;
}

export interface SearchHit {
  symbol: string;
  name: string;
  region: WatchRegion;
  score?: number | null;
}

export interface PriceAlert {
  above?: number;
  below?: number;
}

export type PromptMode = "full" | "anomaly" | "action" | "thesis";
export type RhythmId = "intraday" | "pre" | "post" | "closed";
