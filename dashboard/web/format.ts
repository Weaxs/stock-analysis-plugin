import type { Direction, Numeric, TrendRow, WatchRegion } from "./types.js";

export function num(value: Numeric): number | null {
  if (value === null || value === undefined || value === "") return null;
  const parsed = Number(value);
  return Number.isFinite(parsed) ? parsed : null;
}

const formatters = new Map<number, Intl.NumberFormat>();
export function fixed(value: number, digits: number): string {
  let formatter = formatters.get(digits);
  if (!formatter) {
    formatter = new Intl.NumberFormat("zh-CN", { minimumFractionDigits: digits, maximumFractionDigits: digits });
    formatters.set(digits, formatter);
  }
  return formatter.format(value);
}

export function priceDigits(symbol: string, region: WatchRegion, price: number | null, isIndex: boolean): number {
  if (isIndex) return 2;
  if (region === "fund") return 4;
  if (region === "cn") return /^(?:sh|sz)?[15]\d{5}$/.test(symbol) ? 3 : 2;
  if (region === "hk") return price !== null && price < 10 ? 3 : 2;
  return 2;
}

export function currencySymbol(region: WatchRegion): string {
  switch (region) {
    case "cn":
    case "fund":
      return "¥";
    case "hk":
      return "HK$";
    case "us":
      return "$";
    case "jp":
      return "JP¥";
    case "kr":
      return "₩";
    case "tw":
      return "NT$";
    default:
      return "";
  }
}

export function fmtPrice(value: Numeric, digits: number): string {
  const parsed = num(value);
  return parsed === null ? "—" : fixed(parsed, digits);
}

export function fmtSigned(value: Numeric, digits: number, suffix = ""): string {
  const parsed = num(value);
  if (parsed === null) return "—";
  return `${parsed > 0 ? "+" : parsed < 0 ? "−" : ""}${fixed(Math.abs(parsed), digits)}${suffix}`;
}

export const fmtPct = (value: Numeric) => fmtSigned(value, 2, "%");

export function fmtAmount(value: Numeric): string {
  const parsed = num(value);
  if (parsed === null || parsed <= 0) return "—";
  if (parsed >= 1e12) return `${fixed(parsed / 1e12, 2)}万亿`;
  if (parsed >= 1e8) return `${fixed(parsed / 1e8, 2)}亿`;
  if (parsed >= 1e4) return `${fixed(parsed / 1e4, 1)}万`;
  return fixed(parsed, 0);
}

export function dir(value: Numeric): Direction {
  const parsed = num(value);
  if (parsed === null) return "flat";
  return parsed > 0 ? "up" : parsed < 0 ? "down" : "flat";
}

const clockFmt = new Intl.DateTimeFormat("zh-CN", { hour: "2-digit", minute: "2-digit", hour12: false });
const clockSecFmt = new Intl.DateTimeFormat("zh-CN", { hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false });
const stampFmt = new Intl.DateTimeFormat("zh-CN", { month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hour12: false });

export function clock(value: string | number, withSeconds = false): string {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "";
  return (withSeconds ? clockSecFmt : clockFmt).format(date);
}

export function stamp(value: string): string {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return String(value || "");
  return stampFmt.format(date);
}

export const shortDate = (value: string) => (/^\d{4}-(\d{2})-(\d{2})/.exec(value || "") || []).slice(1).join("/") || value || "";

export function periodChange(rows: TrendRow[] | null | undefined): number | null {
  if (!Array.isArray(rows) || rows.length < 2) return null;
  const first = num(rows[0].close);
  const last = num(rows[rows.length - 1].close);
  return first && last ? (last / first - 1) * 100 : null;
}
