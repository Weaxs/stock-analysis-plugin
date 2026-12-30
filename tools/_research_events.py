"""Stateless research: events."""

import math
from copy import deepcopy

from _data_quality import UNSPECIFIED_BASIS, price_basis_warnings
from _research_inputs import fetch_dataset, integer, number, positive, prices, rows, text
from _stock_codes import research_market


def event_study(p):
    coverage = None
    basis_warnings = []
    if "symbol" in p or "benchmark" in p:
        if "prices" in p or "benchmark_prices" in p:
            raise ValueError("choose symbols or explicit prices, not both")
        if research_market(p["symbol"]) != research_market(p["benchmark"]):
            raise ValueError("stock and benchmark must belong to the same market")
        loaded = fetch_dataset(p["symbol"], p)
        benchmark = fetch_dataset(p["benchmark"], p)
        coverage = {"stock": loaded["coverage"], "benchmark": benchmark["coverage"]}
        basis_warnings = price_basis_warnings(
            {loaded["symbol"]: loaded["price_basis"]}, (benchmark["symbol"], benchmark["price_basis"])
        )
        p = {
            **p,
            "prices": loaded["bars"],
            "benchmark_prices": benchmark["bars"],
            "price_basis": f"stock:{loaded['price_basis']}; benchmark:{benchmark['price_basis']}",
        }
    stock, benchmark = prices(p["prices"]), prices(p["benchmark_prices"])
    text(p["price_basis"], "price_basis")
    horizons = p.get("horizons", [0, 1, 5, 10, 20])
    if not isinstance(horizons, list) or not 1 <= len(horizons) <= 20:
        raise ValueError("horizons must contain 1..20 integers")
    horizons = sorted({integer(h, "horizon", -250, 250) for h in horizons})
    dates = list(stock)
    from _research_events_risk import (
        build_pead_summary,
        normalize_event_specs,
        resolve_event_index,
        summarize_excess_values,
    )

    event_specs, has_details = normalize_event_specs(p, text, number)
    events, intervals = [], []
    for spec in event_specs:
        event_date = spec["event_date"]
        release_session = spec.get("release_session")
        idx = resolve_event_index(dates, event_date, release_session)
        event = {
            "event_date": event_date,
            "effective_date": dates[idx] if idx < len(dates) else None,
            "windows": [],
        }
        for extra_key in ("release_session", "surprise_bucket", "surprise_pct", "label"):
            if extra_key in spec:
                event[extra_key] = spec[extra_key]
        valid_spans = []
        for horizon in horizons:
            window = {
                "horizon": horizon,
                "return_pct": None,
                "benchmark_return_pct": None,
                "excess_return_pct": None,
                "reason": None,
            }
            if horizon >= 0:
                start_idx, end_idx = idx - 1, idx + horizon
            else:
                start_idx, end_idx = idx - 1 + horizon, idx - 1
            if start_idx < 0 or end_idx >= len(dates) or idx >= len(dates):
                window["reason"] = "insufficient_stock_window"
            else:
                start_date, end_date = dates[start_idx], dates[end_idx]
                window.update(
                    {
                        "start_date": start_date,
                        "end_date": end_date,
                        "return_pct": (stock[end_date] / stock[start_date] - 1) * 100,
                    }
                )
                if start_date not in benchmark or end_date not in benchmark:
                    window["reason"] = "missing_benchmark_endpoint"
                else:
                    window["benchmark_return_pct"] = (benchmark[end_date] / benchmark[start_date] - 1) * 100
                    window["excess_return_pct"] = window["return_pct"] - window["benchmark_return_pct"]
                    valid_spans.append((start_idx, end_idx))
            event["windows"].append(window)
        intervals.append((min(s for s, _ in valid_spans), max(e for _, e in valid_spans)) if valid_spans else None)
        events.append(event)
    for i, event in enumerate(events):
        interval = intervals[i]
        if interval is None:
            event["overlaps_other_event"] = False
            continue
        a, b = interval
        event["overlaps_other_event"] = any(
            other is not None and max(a, other[0]) < min(b, other[1]) for j, other in enumerate(intervals) if i != j
        )
    summary = {}
    for horizon in horizons:
        values = [
            w["excess_return_pct"]
            for e in events
            for w in e["windows"]
            if w["horizon"] == horizon and w["excess_return_pct"] is not None
        ]
        summary[str(horizon)] = summarize_excess_values(values)
    result = {
        "price_basis": p["price_basis"],
        "data_coverage": coverage,
        "events": events,
        "summary": summary,
        "warnings": [
            *basis_warnings,
            "Event day is the first supplied stock trading date on/after the date (after_close shifts to the next trading session). Baseline is its prior close; negative horizons measure pre-event drift ending on the prior close. Verify complete, consistently adjusted same-market series; missing rows are not detected as holidays. Excess return is stock minus benchmark buy-and-hold return, not causal attribution. Overlapping events are not independent samples.",
        ],
    }
    if has_details or any(h < 0 for h in horizons):
        result["pead_summary"] = build_pead_summary(events, horizons)
    return result


def robustness(p):
    import pandas as pd
    from _backtest_conditions import CONDITION_OPERATORS, _resolve_refs, get_indicator
    from _backtest_metrics import compute_metrics
    from _backtest_robustness import (
        DEFAULT_COST_MULTIPLIERS,
        classify_reference_regimes,
        compute_benchmark_attribution,
        compute_bias_checks,
        compute_cost_sensitivity,
        compute_regime_breakdown,
        compute_yearly_breakdown,
    )
    from _backtest_simulation import simulate
    from _data_quality import build_data_quality, summarize_data_quality

    capital = positive(p.get("capital", 1000000), "capital")
    train = integer(p.get("train_bars", 126), "train_bars", 30, 1000)
    test = integer(p.get("test_bars", 63), "test_bars", 30, 1000)
    if "cost_multipliers" in p and p["cost_multipliers"] is not None:
        raw_mults = p["cost_multipliers"]
        if not isinstance(raw_mults, list) or not 1 <= len(raw_mults) <= 6:
            raise ValueError("cost_multipliers must be a list of 1..6 numbers")
        cost_multipliers = sorted(dict.fromkeys(float(number(m, "cost_multiplier", 0, 20)) for m in raw_mults))
    else:
        cost_multipliers = list(DEFAULT_COST_MULTIPLIERS)

    benchmark_symbol = None
    benchmark_bars = None
    benchmark_price_basis = UNSPECIFIED_BASIS
    if "benchmark" in p and p["benchmark"] is not None:
        if "benchmark_bars" in p and p["benchmark_bars"] is not None:
            raise ValueError("choose benchmark or benchmark_bars, not both")
        benchmark_symbol = text(p["benchmark"], "benchmark")
        if "symbols" not in p:
            raise ValueError("benchmark symbol requires symbols/start_date/end_date mode; use benchmark_bars offline")
        bench_ds = fetch_dataset(benchmark_symbol, p)
        benchmark_bars = bench_ds["bars"]
        benchmark_price_basis = bench_ds["price_basis"]
    elif "benchmark_bars" in p and p["benchmark_bars"] is not None:
        benchmark_bars = rows(p["benchmark_bars"], "benchmark_bars", 2, 2000)
        prices(benchmark_bars)
        if [bar["date"] for bar in benchmark_bars] != sorted(bar["date"] for bar in benchmark_bars):
            raise ValueError("benchmark_bars must be ordered by date")
        for bar in benchmark_bars:
            o, h, lo, c = (positive(bar[f], f"benchmark {f}") for f in ("open", "high", "low", "close"))
            number(bar.get("volume", 0), "benchmark volume", 0)
            if lo > min(o, c) or h < max(o, c):
                raise ValueError("inconsistent benchmark OHLC")
        benchmark_symbol = text(p.get("benchmark_symbol", "benchmark"), "benchmark_symbol")
    strategies, strategy_errors = {}, {}
    for row in rows(p["strategies"], "strategies", 1, 5):
        name = text(row["name"], "strategy name")
        if name in strategies:
            raise ValueError("strategy must have a unique name")
        strategy = deepcopy(row["strategy"])
        strategies[name] = strategy
        try:
            if not isinstance(strategy, dict) or any(
                not isinstance(strategy.get(field, {}), dict)
                for field in ("parameters", "simulation", "entry", "exit", "position")
            ):
                raise ValueError("strategy sections must be objects")
            _resolve_refs(strategy, strategy.get("parameters", {}))
            if strategy.get("simulation", {}).get("execution", "next_open") != "next_open":
                raise ValueError("robustness requires next_open execution")
        except (ValueError, TypeError, KeyError, OverflowError):
            strategy_errors[name] = "Invalid strategy structure or execution model"
    if "symbols" in p:
        symbols = p["symbols"]
        if "datasets" in p or not isinstance(symbols, list) or not 1 <= len(symbols) <= 5:
            raise ValueError("choose 1..5 symbols or explicit datasets, not both")
        if len(set(symbols)) != len(symbols):
            raise ValueError("duplicate symbols")
        datasets = [fetch_dataset(symbol, p) for symbol in symbols]
    else:
        datasets = p["datasets"]
    results, seen = [], set()
    for dataset in rows(datasets, "datasets", 1, 5):
        symbol = text(dataset["symbol"], "symbol")
        if symbol in seen:
            raise ValueError("duplicate dataset symbol")
        seen.add(symbol)
        text(dataset["price_basis"], "price_basis")
        bars = rows(dataset["bars"], "bars", train + test, 2000)
        prices(bars)
        if [bar["date"] for bar in bars] != sorted(bar["date"] for bar in bars):
            raise ValueError("bars must be ordered by date")
        df = pd.DataFrame(bars)
        df["date"] = pd.to_datetime(df["date"])
        for field in ("open", "high", "low", "close", "volume"):
            for value in df[field]:
                number(value, field, 0)
        if (df[["open", "high", "low", "close"]] <= 0).any().any():
            raise ValueError("OHLC must be positive")
        if ((df["low"] > df[["open", "close"]].min(axis=1)) | (df["high"] < df[["open", "close"]].max(axis=1))).any():
            raise ValueError("inconsistent OHLC")

        def evaluate(frame, name, symbol=symbol, *, include_detail=False):
            if name in strategy_errors:
                return {"name": name, "error": strategy_errors[name]}
            try:
                strategy = strategies[name]
                for side in ("entry", "exit"):
                    config = strategy.get(side, {})
                    if config.get("logic", "all" if side == "entry" else "any") not in ("all", "any"):
                        raise ValueError("condition logic must be all or any")
                    for condition in rows(config.get("conditions", []), "conditions", 0):
                        indicator = text(condition["indicator"], "indicator")
                        if condition["operator"] not in CONDITION_OPERATORS:
                            raise ValueError("unknown condition operator")
                        periods = [
                            integer(condition[field], field, 1, 1000000) if field in condition else None
                            for field in ("period", "fast_period", "slow_period")
                        ]
                        get_indicator(frame, indicator, *periods)
                        number(float(condition["value"]), "condition value")
                    for field in ("stop_loss", "take_profit", "trailing_stop"):
                        if config.get(field) is not None:
                            number(float(config[field]), field)
                sim = simulate(frame.reset_index(drop=True), strategy, capital, symbol)
                start, end = (frame["date"].iloc[i].strftime("%Y-%m-%d") for i in (0, -1))
                metrics = compute_metrics(sim["trades"], sim["equity_curve"], capital, sim["final_equity"], start, end)
                if not math.isfinite(metrics["profit_loss_ratio"]):
                    metrics["profit_loss_ratio"] = None
                entry = {
                    "name": name,
                    "metrics": metrics,
                    "final_equity": sim["final_equity"],
                    "execution": sim["execution"],
                    "costs": sim["costs"],
                }
                if include_detail:
                    entry["_equity_curve"] = sim["equity_curve"]
                    entry["_trades"] = sim["trades"]
                return entry
            except (ValueError, TypeError, KeyError, IndexError, OverflowError):
                return {"name": name, "error": "Invalid strategy or incompatible data"}

        folds = []
        for end_train in range(train, len(df) - test + 1, test):
            training = df.iloc[end_train - train : end_train]
            testing = df.iloc[end_train : end_train + test]
            candidates = [evaluate(training, name) for name in strategies]
            valid = [row for row in candidates if "error" not in row]
            selected = max(valid, key=lambda row: row["final_equity"])["name"] if valid else None
            folds.append(
                {
                    "train_start": training["date"].iloc[0].strftime("%Y-%m-%d"),
                    "train_end": training["date"].iloc[-1].strftime("%Y-%m-%d"),
                    "test_start": testing["date"].iloc[0].strftime("%Y-%m-%d"),
                    "test_end": testing["date"].iloc[-1].strftime("%Y-%m-%d"),
                    "candidates": candidates,
                    "selected": selected,
                    "out_of_sample": evaluate(testing, selected)
                    if selected
                    else {"error": "No valid training candidate"},
                }
            )
        sensitivity_raw = [evaluate(df, name, include_detail=True) for name in strategies]
        sensitivity = []
        cost_sensitivity = {}
        yearly_breakdown = {}
        regime_breakdown = {}
        benchmark_attribution = {}
        ref_bars = benchmark_bars if benchmark_bars else bars
        ref_label = benchmark_symbol if benchmark_bars else symbol
        ref_regimes, ref_closes = classify_reference_regimes(ref_bars)
        for row in sensitivity_raw:
            name = row["name"]
            if "error" in row:
                sensitivity.append(row)
                cost_sensitivity[name] = {"error": row["error"]}
                yearly_breakdown[name] = []
                regime_breakdown[name] = {"error": row["error"]}
                benchmark_attribution[name] = {"available": False, "reason": row["error"]}
                continue
            eq_curve = row.pop("_equity_curve")
            trades = row.pop("_trades")
            sensitivity.append(row)
            cost_sensitivity[name] = compute_cost_sensitivity(
                df, strategies[name], capital, symbol, cost_multipliers, row, simulate, compute_metrics
            )
            first_bar_date = str(bars[0]["date"]) if bars else None
            yearly_breakdown[name] = compute_yearly_breakdown(eq_curve, trades, initial_capital=capital)
            regime_breakdown[name] = compute_regime_breakdown(
                eq_curve, ref_regimes, ref_closes, ref_label, initial_capital=capital, baseline_date=first_bar_date
            )
            benchmark_attribution[name] = compute_benchmark_attribution(
                eq_curve, benchmark_bars, benchmark_symbol, initial_capital=capital, baseline_date=first_bar_date
            )

        bias_checks = compute_bias_checks(
            bars, folds, cost_sensitivity, yearly_breakdown, rejected_strategies=strategy_errors
        )
        results.append(
            {
                "symbol": symbol,
                "price_basis": dataset["price_basis"],
                "data_coverage": dataset.get("coverage"),
                "folds": folds,
                "sensitivity": sensitivity,
                "cost_sensitivity": cost_sensitivity,
                "yearly_breakdown": yearly_breakdown,
                "regime_breakdown": regime_breakdown,
                "benchmark_attribution": benchmark_attribution,
                "bias_checks": bias_checks,
                "unused_tail_bars": (len(df) - train) % test,
            }
        )
    dataset_qualities = []
    basis_warnings = []
    for ds_res, ds_in in zip(results, datasets):
        last_date = ds_in["bars"][-1]["date"] if ds_in.get("bars") else None
        warn_details = [c["detail"] for c in ds_res["bias_checks"] if c["status"] == "warn"]
        missing = ["benchmark"] if not benchmark_bars else []
        comp = [f"{ds_res['symbol']} price_basis={ds_res['price_basis']}"]
        if benchmark_symbol:
            basis_warnings.extend(
                price_basis_warnings(
                    {ds_res["symbol"]: ds_res["price_basis"]}, (benchmark_symbol, benchmark_price_basis)
                )
            )
            comp.append(f"{benchmark_symbol} price_basis={benchmark_price_basis}")
        dataset_qualities.append(
            build_data_quality(
                as_of=last_date,
                source="symbols_fetch" if "symbols" in p else "caller_datasets",
                missing=missing,
                comparability=comp,
                limitations=warn_details,
            )
        )
    return {
        "selection_metric": "training total_return",
        "datasets": results,
        "data_quality": summarize_data_quality(dataset_qualities),
        "warnings": [
            *basis_warnings,
            "Each fold starts in cash with independently initialized indicators; windows are not a continuous portfolio. Training selects only supplied candidates; full-window sensitivity is in-sample, not validation. Per-symbol selection is independent; no automatic universe selection. Supplied adjusted OHLC, costs, corporate actions and historical price-limit limitations of run_backtest still apply. Missing trading dates and survivorship bias cannot be verified from input alone.",
        ],
    }
