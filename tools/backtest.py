#!/usr/bin/env python3
"""AlphaEvo — strategy backtesting engine with YAML DSL."""

import argparse
import json
import math
import os
import sys
from bisect import bisect_left, bisect_right
from datetime import datetime, timedelta

import numpy as np
import pandas as pd
import yaml

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

# Preserve the public indicator and simulation imports used by strategy scripts.
from _backtest_conditions import (  # noqa: F401
    CONDITION_OPERATORS,
    DEFAULT_INDICATOR_PERIODS,
    DEFAULT_TREND_PERIODS,
    _entry_warmup_warnings,
    _resolve_refs,
    _strategy_warmup_bars,
    _substitute,
    check_condition,
    compute_bollinger_position,
    compute_ema,
    compute_ema_diff,
    compute_ma,
    compute_ma_diff,
    compute_macd_dea,
    compute_macd_dif,
    compute_macd_hist,
    compute_price_change,
    compute_rsi,
    compute_volume_ratio,
    evaluate_conditions,
    get_indicator,
)
from _backtest_metrics import (
    compute_metrics,
    diagnose,
    diagnose_advanced,
    evaluate_result,
    sample_curve,
)
from _backtest_portfolio import (
    _infer_currency as _infer_currency,
)
from _backtest_portfolio import (
    _parse_portfolio_config as _parse_portfolio_config,
)
from _backtest_portfolio import (
    _schedule_bucket as _schedule_bucket,
)
from _backtest_portfolio import (
    simulate_portfolio,
)
from _backtest_simulation import simulate, simulate_monthly_market  # noqa: F401
from _data_quality import price_basis_warnings
from _price_data import fetch_kline, series_basis
from _stock_codes import _canonical_symbol
from _subproc import error_message, json_safe, utf8_stdio

# --------------- Strategy Loading ---------------


def load_strategy(path: str) -> dict:
    with open(path, encoding="utf-8") as f:
        strat = yaml.safe_load(f)
    params = strat.get("parameters", {})
    _resolve_refs(strat, params)
    return strat


def _benchmark_comparison(
    symbol: str, start: str, end: str, strategy_return: float, execution: str = "next_open"
) -> dict:
    """Buy-and-hold benchmark over the same window; degrades to an error note on fetch failure."""
    try:
        df = fetch_kline(symbol, start, end)
        basis = series_basis(df)
    except Exception as e:
        return {"symbol": symbol, "error": error_message(e)}
    if len(df) < 2:
        return {"symbol": symbol, "error": f"Insufficient benchmark data: {len(df)} rows"}
    dates = pd.to_datetime(df["date"], errors="coerce")
    if dates.isna().any():
        return {"symbol": symbol, "error": "Benchmark dates must be valid"}
    actual_start, actual_end = str(dates.iloc[0].date()), str(dates.iloc[-1].date())
    if (actual_start, actual_end) != (start, end):
        return {
            "symbol": symbol,
            "error": f"Benchmark data covers {actual_start} to {actual_end}; requested {start} to {end}",
        }
    entry_column = "open" if execution == "next_open" else "close"
    first, last = float(df[entry_column].iloc[0]), float(df["close"].iloc[-1])
    if not all(math.isfinite(price) and price > 0 for price in (first, last)):
        return {"symbol": symbol, "error": "Benchmark first and last prices must be finite and positive"}
    total_return = (last - first) / first
    return {
        "symbol": symbol,
        "price_basis": basis,
        "total_return": round(total_return, 4),
        "excess_return": round(strategy_return - total_return, 4),
    }


def _with_benchmark(result: dict, sim: dict, benchmark, start: str, end: str) -> dict:
    bases = sim["price_basis_by_symbol"]
    result["price_basis_by_symbol"] = bases
    benchmark_basis = None
    if benchmark:
        symbol = str(benchmark)
        first = sim["equity_curve"][0]["date"] if sim["equity_curve"] else start
        performance = sim["time_weighted_return"] if sim.get("contributions") else result["metrics"]["total_return"]
        comparison = _benchmark_comparison(symbol, first, end, performance, sim["execution"]["model"])
        result["benchmark"] = comparison
        if "price_basis" in comparison:
            benchmark_basis = (symbol, comparison["price_basis"])
    result["warnings"].extend(price_basis_warnings(bases, benchmark_basis))
    return result


def run_backtest(strategy_path: str, symbol: str, start: str | None, end: str | None, capital: float) -> dict:
    strategy = load_strategy(strategy_path)

    if not end:
        end = datetime.now().strftime("%Y-%m-%d")
    if not start:
        start = (datetime.now() - timedelta(days=365)).strftime("%Y-%m-%d")

    symbols = [s.strip() for s in str(symbol).split(",") if s.strip()]
    if not symbols:
        return {"error": "At least one stock symbol is required"}
    use_portfolio = (
        len(symbols) > 1
        or bool(strategy.get("portfolio"))
        or bool(strategy.get("dca"))
        or (strategy.get("position") or {}).get("max_positions", 1) != 1
    )
    if use_portfolio and len(symbols) == 1 and not strategy.get("portfolio") and not strategy.get("dca"):
        # Keep single-symbol max_positions != 1 validation error in single-position simulate()
        use_portfolio = False

    if use_portfolio:
        from concurrent.futures import ThreadPoolExecutor

        # Validate canonical symbol uniqueness before issuing any fetches
        seen_canon: dict[str, str] = {}
        for sym in symbols:
            canon = _canonical_symbol(sym)
            if canon in seen_canon:
                return {"error": f"Duplicate instrument in portfolio: {seen_canon[canon]!r} and {sym!r}"}
            seen_canon[canon] = sym

        warmup = _strategy_warmup_bars(strategy)
        datasets: dict[str, pd.DataFrame] = {}
        coverage = {}
        with ThreadPoolExecutor(max_workers=min(len(symbols), 4)) as pool:
            fetched = {sym: pool.submit(fetch_kline, sym, start, end, True, warmup) for sym in symbols}
            for sym in symbols:
                df = fetched[sym].result()
                ev = df[(df["date"] >= start) & (df["date"] <= end)]
                if len(ev) < 30:
                    return {"error": f"Insufficient data for {sym}: {len(ev)} rows (need at least 30)"}
                datasets[sym] = df
                coverage[sym] = {
                    "start": ev["date"].iloc[0].date().isoformat(),
                    "end": ev["date"].iloc[-1].date().isoformat(),
                    "bars": len(ev),
                }
        requested_period = f"{start} to {end}"
        actual_start = min(item["start"] for item in coverage.values())
        actual_end = max(item["end"] for item in coverage.values())
        warnings = []
        if actual_start != start or actual_end != end:
            warnings.append(f"Actual data covers {actual_start} to {actual_end}; requested {requested_period}")
        for sym, item in coverage.items():
            if (item["start"], item["end"]) != (actual_start, actual_end):
                warnings.append(
                    f"{sym} coverage is {item['start']} to {item['end']}; portfolio is {actual_start} to {actual_end}"
                )
        sim = simulate_portfolio(datasets, strategy, capital, start=actual_start)
        warnings.extend(sim["warnings"])
        session_dates = [row["date"] for row in sim["equity_curve"]]
        for sym, item in coverage.items():
            span = bisect_right(session_dates, item["end"]) - bisect_left(session_dates, item["start"])
            missing = span - item["bars"]
            if missing > 0:
                warnings.append(f"{sym} has {missing} missing sessions within its data coverage")
        for holding in sim["final_holdings"]:
            if holding["price_date"] < actual_end:
                warnings.append(f"{holding['symbol']} uses a stale final mark from {holding['price_date']}")
        final = sim["final_equity"]
        total_in = sim["total_contributed"]
        has_dca = bool(sim.get("contributions"))
        risk_curve = sim["twr_curve"] if has_dca else sim["equity_curve"]
        metrics = compute_metrics(
            sim["trades"],
            sim["equity_curve"],
            total_in,
            final,
            actual_start,
            actual_end,
            risk_curve=risk_curve,
            risk_initial=capital,
            annual_return_basis=sim["time_weighted_return"] if has_dca else None,
        )
        if has_dca:
            metrics["time_weighted_return"] = sim["time_weighted_return"]
        allocation = sim["mode"] == "portfolio_allocation"
        result = {
            "strategy": strategy.get("name", "unnamed"),
            "symbol": symbol,
            "symbols": symbols,
            "mode": sim["mode"],
            "currency": sim["currency"],
            "period": f"{actual_start} to {actual_end}",
            "requested_period": requested_period,
            "warnings": warnings,
            "initial_capital": capital,
            "total_contributed": total_in,
            "data_coverage": coverage,
            "final_capital": final,
            "final_cash": sim["final_cash"],
            "final_holdings": sim["final_holdings"],
            "portfolio": sim["portfolio"],
            "costs": sim["costs"],
            "execution": sim["execution"],
            "metrics": metrics,
            "trades": sim["trades"],
            "equity_curve": sample_curve(sim["equity_curve"]),
            "diagnosis": diagnose(metrics, sim["trades"], allocation=allocation),
            "diagnostics": diagnose_advanced(metrics, sim["trades"], risk_curve, strategy, allocation=allocation),
        }
        if sim.get("contributions"):
            result["contributions"] = sim["contributions"]
        return _with_benchmark(result, sim, strategy.get("benchmark"), actual_start, actual_end)

    df = fetch_kline(symbol, start, end, True, _strategy_warmup_bars(strategy))
    evaluation = df[(df["date"] >= start) & (df["date"] <= end)]
    if len(evaluation) < 30:
        return {"error": f"Insufficient data: {len(evaluation)} rows (need at least 30)"}

    requested_period = f"{start} to {end}"
    actual_start = evaluation["date"].iloc[0].strftime("%Y-%m-%d")
    actual_end = evaluation["date"].iloc[-1].strftime("%Y-%m-%d")
    warnings = []
    if actual_start != start or actual_end != end:
        warnings.append(f"Actual data covers {actual_start} to {actual_end}; requested {requested_period}")
    start, end = actual_start, actual_end
    execution = strategy.get("simulation", {}).get("execution", "next_open")
    first_bar = max(1, int(df["date"].searchsorted(pd.Timestamp(start))))
    signal_idx = first_bar if execution == "same_close" else first_bar - 1
    warnings.extend(_entry_warmup_warnings(df, (strategy.get("entry") or {}).get("conditions", []), signal_idx, {}))
    sim = simulate(df, strategy, capital, symbol, start=start)
    final = sim["final_equity"]
    metrics = compute_metrics(sim["trades"], sim["equity_curve"], capital, final, start, end)

    result = {
        "strategy": strategy.get("name", "unnamed"),
        "symbol": symbol,
        "period": f"{start} to {end}",
        "requested_period": requested_period,
        "warnings": warnings,
        "initial_capital": capital,
        "final_capital": final,
        "costs": sim["costs"],
        "execution": sim["execution"],
        "metrics": metrics,
        "trades": sim["trades"],
        "equity_curve": sample_curve(sim["equity_curve"]),
        "diagnosis": diagnose(metrics, sim["trades"]),
        "diagnostics": diagnose_advanced(metrics, sim["trades"], sim["equity_curve"], strategy),
    }
    return _with_benchmark(result, sim, strategy.get("benchmark"), start, end)


# --------------- Signal Evaluation ---------------


def _signal_context(df: pd.DataFrame) -> dict:
    """Precompute every indicator series the signal checkers need, once per
    evaluate_signal call (the old lambdas recomputed them per bar — O(n²))."""
    close = df["close"]
    return {
        "dif": compute_macd_dif(close),
        "dea": compute_macd_dea(close),
        "rsi14": compute_rsi(close, 14),
        "ma5": compute_ma(close, 5),
        "ma20": compute_ma(close, 20),
        "close": close,
        "high": df["high"],
        "low": df["low"],
        "volume": df["volume"],
    }


SIGNAL_DEFINITIONS = {
    "macd_golden_cross": lambda c, i: (
        i >= 1
        and float(c["dif"].iloc[i]) > float(c["dea"].iloc[i])
        and float(c["dif"].iloc[i - 1]) <= float(c["dea"].iloc[i - 1])
    ),
    "macd_death_cross": lambda c, i: (
        i >= 1
        and float(c["dif"].iloc[i]) < float(c["dea"].iloc[i])
        and float(c["dif"].iloc[i - 1]) >= float(c["dea"].iloc[i - 1])
    ),
    "rsi_oversold": lambda c, i: float(c["rsi14"].iloc[i]) < 30,
    "rsi_overbought": lambda c, i: float(c["rsi14"].iloc[i]) > 70,
    "breakout_20d": lambda c, i: (
        i >= 20
        and float(c["close"].iloc[i]) > float(c["high"].iloc[i - 20 : i].max())
        and float(c["close"].iloc[i - 1]) <= float(c["high"].iloc[i - 20 : i].max())
    ),
    "breakdown_20d": lambda c, i: (
        i >= 20
        and float(c["close"].iloc[i]) < float(c["low"].iloc[i - 20 : i].min())
        and float(c["close"].iloc[i - 1]) >= float(c["low"].iloc[i - 20 : i].min())
    ),
    "volume_surge": lambda c, i: (
        i >= 20 and float(c["volume"].iloc[i]) > 2.0 * float(c["volume"].iloc[i - 20 : i].mean())
    ),
    "ma_golden_cross": lambda c, i: (
        i >= 20
        and float(c["ma5"].iloc[i]) > float(c["ma20"].iloc[i])
        and float(c["ma5"].iloc[i - 1]) <= float(c["ma20"].iloc[i - 1])
    ),
    "ma_death_cross": lambda c, i: (
        i >= 20
        and float(c["ma5"].iloc[i]) < float(c["ma20"].iloc[i])
        and float(c["ma5"].iloc[i - 1]) >= float(c["ma20"].iloc[i - 1])
    ),
}


def evaluate_signal(symbol: str, signal_name: str, forward_days: list[int] = None, lookback: int = 250) -> dict:
    if forward_days is None:
        forward_days = [3, 5, 10]
    if signal_name not in SIGNAL_DEFINITIONS:
        return {"error": f"Unknown signal: {signal_name}. Available: {list(SIGNAL_DEFINITIONS.keys())}"}

    checker = SIGNAL_DEFINITIONS[signal_name]
    end = datetime.now().strftime("%Y-%m-%d")
    start = (datetime.now() - timedelta(days=int(lookback * 1.5))).strftime("%Y-%m-%d")
    df = fetch_kline(symbol, start, end)
    if len(df) < 30:
        return {"error": f"Insufficient data: {len(df)} rows"}

    max_fwd = max(forward_days)
    ctx = _signal_context(df)
    occurrences = []
    for i in range(20, len(df) - max_fwd):
        try:
            if checker(ctx, i):
                entry_price = float(df["close"].iloc[i])
                date_str = (
                    str(df["date"].iloc[i].date()) if hasattr(df["date"].iloc[i], "date") else str(df["date"].iloc[i])
                )
                fwd_returns = {}
                for fd in forward_days:
                    if i + fd < len(df):
                        fwd_price = float(df["close"].iloc[i + fd])
                        fwd_returns[f"return_{fd}d"] = round((fwd_price - entry_price) / entry_price * 100, 2)
                occurrences.append({"date": date_str, "price": round(entry_price, 2), **fwd_returns})
        except Exception:
            continue

    if not occurrences:
        return {"signal": signal_name, "symbol": symbol, "occurrences": 0, "note": "No signal found in period"}

    result = {"signal": signal_name, "symbol": symbol, "occurrences": len(occurrences)}
    for fd in forward_days:
        key = f"return_{fd}d"
        vals = [o[key] for o in occurrences if key in o]
        if vals:
            result[f"avg_return_{fd}d"] = round(np.mean(vals), 2)
            result[f"win_rate_{fd}d"] = round(sum(1 for v in vals if v > 0) / len(vals), 4)
    result["samples"] = occurrences[-10:]
    return result


def main():
    parser = argparse.ArgumentParser(description="AlphaEvo strategy backtester")
    sub = parser.add_subparsers(dest="command")

    p_run = sub.add_parser("run")
    p_run.add_argument("strategy", help="Path to strategy YAML file")
    p_run.add_argument("symbol", help="Stock symbol")
    p_run.add_argument("--start", help="Start date (YYYY-MM-DD)")
    p_run.add_argument("--end", help="End date (YYYY-MM-DD)")
    p_run.add_argument("--capital", type=float, default=1000000)

    p_eval = sub.add_parser("evaluate")
    p_eval.add_argument("result", help="Path to result JSON file")

    p_sig = sub.add_parser("evaluate_signal")
    p_sig.add_argument("symbol", help="Stock symbol")
    p_sig.add_argument("signal", help="Signal name (e.g. macd_golden_cross)")
    p_sig.add_argument("--forward", default="3,5,10", help="Comma-separated forward days")
    p_sig.add_argument("--lookback", type=int, default=250)

    args = parser.parse_args()
    if not args.command:
        parser.print_help()
        sys.exit(1)

    try:
        if args.command == "run":
            result = run_backtest(args.strategy, args.symbol, args.start, args.end, args.capital)
        elif args.command == "evaluate":
            result = evaluate_result(args.result)
        elif args.command == "evaluate_signal":
            fwd = [int(x) for x in args.forward.split(",")]
            result = evaluate_signal(args.symbol, args.signal, fwd, args.lookback)
        else:
            result = {"error": f"Unknown command: {args.command}"}
    except Exception as e:
        # A traceback would leave stdout empty; hosts need valid JSON even on failure.
        print(json.dumps({"error": error_message(e)}, ensure_ascii=False))
        sys.exit(1)

    print(json.dumps(json_safe(result), ensure_ascii=False, default=str))
    if "error" in result:
        sys.exit(1)


if __name__ == "__main__":
    utf8_stdio()
    main()
