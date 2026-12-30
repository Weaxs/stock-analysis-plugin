#!/usr/bin/env python3
"""Batch watchlist analysis — run gather_analysis for multiple stocks with concurrency control."""

import argparse
import json
import math
import os
import re
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import nullcontext
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _stock_codes import _canonical_symbol
from _subproc import error_message, utf8_stdio
from gather import Collection, gather_analysis

MAX_WATCHLIST = 30
# Match String.trim() in dashboard/watchlist-store.ts, including a pasted BOM, excluding U+0085 and C0 separators.
_WATCHLIST_WHITESPACE = (
    "\t\n\v\f\r \u00a0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007"
    "\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000\ufeff"
)


def has_analysis_data(data) -> bool:
    if not isinstance(data, dict):
        return False
    for key, field in (("quote", "price"), ("kline", "close"), ("technical", "signal_score")):
        payload = data.get(key)
        rows = payload if isinstance(payload, list) else [payload]
        for row in rows:
            if not isinstance(row, dict) or "error" in row:
                continue
            value = row.get(field)
            if isinstance(value, (int, float)) and math.isfinite(value) and (key == "technical" or value > 0):
                return True
    return False


def unique_symbols(symbols: list[str]) -> list[str]:
    first = {}
    for symbol in symbols:
        first.setdefault(_canonical_symbol(symbol), symbol)
    return list(first.values())


def analyze_watchlist(symbols: list[str], workers: int = 3, *, session=None, on_result=None) -> dict:
    if isinstance(workers, bool) or not isinstance(workers, int) or workers <= 0:
        return {"error": "workers must be a positive integer"}
    symbols = unique_symbols(symbols)
    results = {}
    success = 0
    failed = 0

    with Collection() if session is None else nullcontext(session) as session:

        def analyze(sym):
            data = gather_analysis(sym, session=session)
            if on_result is not None:
                on_result(sym, data)
            return data

        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = {pool.submit(analyze, sym): sym for sym in symbols}
            for future in as_completed(futures):
                sym = futures[future]
                try:
                    data = future.result()
                    results[sym] = data
                    if has_analysis_data(data):
                        success += 1
                    else:
                        failed += 1
                except Exception:
                    results[sym] = None
                    failed += 1

    return {
        "results": results,
        "summary": {"total": len(symbols), "success": success, "failed": failed},
    }


def get_watchlist() -> dict:
    configured = os.environ.get("STOCK_WATCHLIST_FILE")
    data_root = Path(os.environ.get("DSH_HOME") or Path.home() / ".dsh")
    path = Path(configured) if configured else data_root / "stock-analysis" / "watchlist.json"
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"symbols": [], "count": 0}

    if not isinstance(payload, dict):
        raise ValueError("Watchlist file must be an object")
    version = payload.get("version", 1)
    if isinstance(version, bool) or version not in (1, 2):
        raise ValueError("Unsupported watchlist version")
    field, other = ("instruments", "symbols") if version == 2 else ("symbols", "instruments")
    values = payload.get(field)
    if other in payload or not isinstance(values, list):
        raise ValueError(f"Watchlist version {version} requires {field} without {other}")
    symbols = []
    for value in values:
        if not isinstance(value, str):
            raise ValueError("Watchlist symbols must be strings")
        upper = value.strip(_WATCHLIST_WHITESPACE).upper()
        if not re.fullmatch(r"[A-Z0-9][A-Z0-9.-]{0,31}", upper):
            raise ValueError("Watchlist contains an invalid symbol")
        symbol = upper.lower() if re.fullmatch(r"(?:SH|SZ|BJ)[0-9]{6}", upper) else upper
        symbols.append(symbol)
    symbols = unique_symbols(symbols)
    if len(symbols) > MAX_WATCHLIST:
        raise ValueError(f"Watchlist may contain at most {MAX_WATCHLIST} unique symbols")
    return {"symbols": symbols, "count": len(symbols)}


def main():
    parser = argparse.ArgumentParser(description="Batch watchlist analysis")
    sub = parser.add_subparsers(dest="command")

    sub.add_parser("list", help="Read the dsh dashboard watchlist")

    p_analyze = sub.add_parser("analyze")
    p_analyze.add_argument("symbols", help="Comma-separated stock codes")
    p_analyze.add_argument("--workers", type=int, default=3, help="Concurrency level (default 3)")

    args = parser.parse_args()

    if args.command == "analyze":
        codes = [c.strip() for c in args.symbols.split(",") if c.strip()]
        if not codes:
            print(json.dumps({"error": "No valid symbols provided"}))
            sys.exit(1)
        result = analyze_watchlist(codes, workers=args.workers)
    elif args.command == "list":
        try:
            result = get_watchlist()
        except (OSError, ValueError) as exc:
            result = {"error": error_message(exc)}
    else:
        parser.print_help()
        sys.exit(1)
    json.dump(result, sys.stdout, ensure_ascii=False, indent=2)
    print()
    if "error" in result:
        sys.exit(1)


if __name__ == "__main__":
    utf8_stdio()
    main()
