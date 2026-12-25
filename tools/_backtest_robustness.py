"""Extended backtest robustness analytics for validate_backtest (Q2)."""

from __future__ import annotations

import math
from copy import deepcopy
from datetime import date
from typing import Any

DEFAULT_COST_MULTIPLIERS = [1.0, 1.5, 2.0]


def _finite(value: Any, digits: int = 4) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    return round(float(value), digits)


def _compound_pct(daily_returns: list[float]) -> float | None:
    acc = 1.0
    for r in daily_returns:
        acc *= 1.0 + r
        if not math.isfinite(acc):
            return None
    return _finite((acc - 1.0) * 100.0, 4)


def _max_drawdown_pct(equities: list[float]) -> float:
    if not equities:
        return 0.0
    peak, worst = equities[0], 0.0
    for val in equities:
        peak = max(peak, val)
        if peak > 0:
            worst = min(worst, (val - peak) / peak * 100.0)
    return round(abs(worst), 4)


def compute_cost_sensitivity(
    df,
    strategy: dict[str, Any],
    capital: float,
    symbol: str,
    multipliers: list[float],
    base_result: dict[str, Any],
    simulate_fn,
    compute_metrics_fn,
) -> dict[str, Any]:
    """Scale baseline transaction costs across sorted multipliers, reusing the 1.0x run."""
    base_costs = base_result["costs"]
    base_slip = float(base_costs.get("slippage") or 0.0)
    base_comm = float(base_costs.get("commission") or 0.0)
    base_tax = float(base_costs.get("stamp_tax") or 0.0)
    start, end = df["date"].iloc[0].strftime("%Y-%m-%d"), df["date"].iloc[-1].strftime("%Y-%m-%d")

    def _row(mult: float, costs: dict[str, Any], metrics: dict[str, Any], final_eq: float) -> dict[str, Any]:
        return {
            "multiplier": mult,
            "slippage": _finite(costs.get("slippage"), 6),
            "commission": _finite(costs.get("commission"), 6),
            "stamp_tax": _finite(costs.get("stamp_tax"), 6),
            "commission_paid": _finite(costs.get("commission_paid"), 2),
            "total_return": _finite(metrics.get("total_return"), 4),
            "sharpe_ratio": _finite(metrics.get("sharpe_ratio"), 4),
            "max_drawdown": _finite(metrics.get("max_drawdown"), 4),
            "final_equity": _finite(final_eq, 2),
        }

    scenarios: list[dict[str, Any]] = []
    for mult in multipliers:
        if math.isclose(mult, 1.0, rel_tol=0.0, abs_tol=1e-12):
            scenarios.append(_row(mult, base_costs, base_result["metrics"], base_result["final_equity"]))
            continue
        scaled = deepcopy(strategy)
        sim_cfg = dict(scaled.get("simulation") or {})
        sim_cfg.update(slippage=base_slip * mult, commission=base_comm * mult, stamp_tax=base_tax * mult)
        scaled["simulation"] = sim_cfg
        if sim_cfg["commission"] + sim_cfg["stamp_tax"] >= 1.0:
            scenarios.append({"multiplier": mult, "error": "Scaled commission + stamp_tax >= 100%"})
            continue
        try:
            sim = simulate_fn(df.reset_index(drop=True), scaled, capital, symbol)
            metrics = compute_metrics_fn(sim["trades"], sim["equity_curve"], capital, sim["final_equity"], start, end)
            scenarios.append(_row(mult, sim["costs"], metrics, sim["final_equity"]))
        except (ValueError, TypeError, KeyError, IndexError, OverflowError):
            scenarios.append({"multiplier": mult, "error": "Cost sensitivity simulation failed"})

    valid = [s for s in scenarios if "error" not in s and s.get("total_return") is not None]
    breakeven = None
    for left, right in zip(valid, valid[1:]):
        r1, r2 = left["total_return"], right["total_return"]
        if r1 > 0 >= r2 and r1 != r2:
            breakeven = round(left["multiplier"] + (r1 / (r1 - r2)) * (right["multiplier"] - left["multiplier"]), 4)
            break

    return {
        "base_costs": {
            "slippage": round(base_slip, 6),
            "commission": round(base_comm, 6),
            "stamp_tax": round(base_tax, 6),
        },
        "scenarios": scenarios,
        "breakeven_multiplier": breakeven,
    }


def compute_yearly_breakdown(
    equity_curve: list[dict[str, Any]],
    trades: list[dict[str, Any]],
    *,
    initial_capital: float | None = None,
) -> list[dict[str, Any]]:
    """Split an equity curve into calendar years with return, drawdown, and closed trade counts."""
    if not equity_curve:
        return []

    by_year: dict[str, list[dict[str, Any]]] = {}
    for row in equity_curve:
        by_year.setdefault(str(row["date"])[:4], []).append(row)

    sell_counts: dict[str, int] = {}
    for trade in trades or []:
        if trade.get("type") == "sell" and isinstance(trade.get("date"), str):
            yr = trade["date"][:4]
            sell_counts[yr] = sell_counts.get(yr, 0) + 1

    out: list[dict[str, Any]] = []
    prev_end = initial_capital if initial_capital and initial_capital > 0 else None
    for yr in sorted(by_year):
        rows = by_year[yr]
        equities = [float(r["equity"]) for r in rows]
        start_eq = prev_end if prev_end and prev_end > 0 else equities[0]
        end_eq = equities[-1]
        ret_pct = _finite(((end_eq - start_eq) / start_eq * 100.0) if start_eq > 0 else 0.0, 4)
        out.append(
            {
                "year": yr,
                "start_date": rows[0]["date"],
                "end_date": rows[-1]["date"],
                "bars": len(rows),
                "return_pct": ret_pct,
                "max_drawdown_pct": _finite(_max_drawdown_pct([start_eq, *equities]), 4),
                "closed_trades": sell_counts.get(yr, 0),
                "positive": bool(ret_pct is not None and ret_pct > 0),
            }
        )
        prev_end = end_eq
    return out


def classify_reference_regimes(reference_bars: list[dict[str, Any]]) -> tuple[dict[str, str], dict[str, float]]:
    """Precompute MA20/MA60 + 20-bar trend regime labels and close map once per dataset."""
    dates = [str(b["date"]) for b in reference_bars]
    closes = [float(b["close"]) for b in reference_bars]
    regimes: dict[str, str] = {}
    close_map: dict[str, float] = {}
    for i, (d, c) in enumerate(zip(dates, closes)):
        if c > 0:
            close_map[d] = c
        if len(closes) < 60:
            regimes[d] = "insufficient_history"
        elif i < 59:
            regimes[d] = "warmup"
        else:
            ma20 = sum(closes[i - 19 : i + 1]) / 20.0
            ma60 = sum(closes[i - 59 : i + 1]) / 60.0
            ret20 = (c / closes[i - 20] - 1.0) if closes[i - 20] > 0 else 0.0
            if ma20 > ma60 and ret20 > 0.02:
                regimes[d] = "uptrend"
            elif ma20 < ma60 and ret20 < -0.02:
                regimes[d] = "downtrend"
            else:
                regimes[d] = "sideways"
    return regimes, close_map


def compute_regime_breakdown(
    equity_curve: list[dict[str, Any]],
    ref_regimes: dict[str, str],
    ref_closes: dict[str, float],
    reference_label: str,
    *,
    initial_capital: float | None = None,
    baseline_date: str | None = None,
) -> dict[str, Any]:
    """Attribute aligned period returns by precomputed market regime."""
    aligned = [
        (str(r["date"]), float(r["equity"]), ref_closes[str(r["date"])], ref_regimes[str(r["date"])])
        for r in equity_curve
        if str(r["date"]) in ref_closes and str(r["date"]) in ref_regimes and float(r["equity"]) > 0
    ]

    buckets: dict[str, dict[str, list[float]]] = {}
    total_days = 0
    if (
        aligned
        and initial_capital
        and initial_capital > 0
        and equity_curve
        and aligned[0][0] == str(equity_curve[0]["date"])
    ):
        pre_date = None
        if baseline_date is not None:
            if baseline_date in ref_closes and baseline_date < aligned[0][0]:
                pre_date = baseline_date
        else:
            prev_dates = [d for d in ref_closes if d < aligned[0][0]]
            if prev_dates:
                candidate = prev_dates[-1]
                try:
                    if (date.fromisoformat(aligned[0][0][:10]) - date.fromisoformat(candidate[:10])).days <= 15:
                        pre_date = candidate
                except ValueError:
                    pass
        if pre_date is not None:
            pre_ref_close = ref_closes[pre_date]
            if pre_ref_close > 0:
                bucket = buckets.setdefault(aligned[0][3], {"strat": [], "ref": []})
                bucket["strat"].append(aligned[0][1] / initial_capital - 1.0)
                bucket["ref"].append(aligned[0][2] / pre_ref_close - 1.0)
                total_days += 1

    if len(aligned) < 2 and total_days == 0:
        return {"reference": reference_label, "method": "ma20_ma60_ret20", "total_aligned_days": 0, "regimes": {}}

    for prev, cur in zip(aligned, aligned[1:]):
        bucket = buckets.setdefault(cur[3], {"strat": [], "ref": []})
        bucket["strat"].append(cur[1] / prev[1] - 1.0)
        bucket["ref"].append(cur[2] / prev[2] - 1.0)
        total_days += 1

    regimes_out = {}
    for name in ("uptrend", "sideways", "downtrend", "warmup", "insufficient_history"):
        if name not in buckets:
            continue
        s_ret = _compound_pct(buckets[name]["strat"])
        r_ret = _compound_pct(buckets[name]["ref"])
        regimes_out[name] = {
            "days": len(buckets[name]["strat"]),
            "share_pct": round(len(buckets[name]["strat"]) / total_days * 100.0, 2),
            "strategy_return_pct": s_ret,
            "reference_return_pct": r_ret,
            "excess_return_pct": _finite(s_ret - r_ret, 4) if s_ret is not None and r_ret is not None else None,
        }
    return {
        "reference": reference_label,
        "method": "ma20_ma60_ret20",
        "total_aligned_days": total_days,
        "regimes": regimes_out,
    }


def compute_benchmark_attribution(
    equity_curve: list[dict[str, Any]],
    benchmark_bars: list[dict[str, Any]] | None,
    benchmark_symbol: str | None,
    *,
    initial_capital: float | None = None,
    baseline_date: str | None = None,
) -> dict[str, Any]:
    """Compare strategy equity curve against aligned benchmark close prices."""
    if not benchmark_bars:
        return {"available": False, "reason": "no_benchmark_supplied"}

    bench_map = {str(b["date"]): float(b["close"]) for b in benchmark_bars if float(b["close"]) > 0}
    bench_open_map = {
        str(b["date"]): float(b["open"])
        for b in benchmark_bars
        if b.get("open") is not None and not isinstance(b.get("open"), bool) and float(b["open"]) > 0
    }
    eq_pos = {str(r["date"]): idx for idx, r in enumerate(equity_curve)}
    aligned = [
        (str(r["date"]), float(r["equity"]), bench_map[str(r["date"])])
        for r in equity_curve
        if str(r["date"]) in bench_map and float(r["equity"]) > 0
    ]

    has_pre_baseline = False
    series = list(aligned)
    if (
        aligned
        and initial_capital
        and initial_capital > 0
        and equity_curve
        and aligned[0][0] == str(equity_curve[0]["date"])
    ):
        pre_date = None
        if baseline_date is not None:
            if baseline_date in bench_map and baseline_date < aligned[0][0]:
                pre_date = baseline_date
        else:
            prev_dates = [d for d in bench_map if d < aligned[0][0]]
            if prev_dates:
                candidate = prev_dates[-1]
                try:
                    if (date.fromisoformat(aligned[0][0][:10]) - date.fromisoformat(candidate[:10])).days <= 15:
                        pre_date = candidate
                except ValueError:
                    pass
        if pre_date is not None:
            series.insert(0, (pre_date, float(initial_capital), bench_map[pre_date]))
            has_pre_baseline = True
        elif aligned[0][0] in bench_open_map:
            series.insert(0, (aligned[0][0], float(initial_capital), bench_open_map[aligned[0][0]]))
            has_pre_baseline = True

    if len(series) < 2:
        return {"available": False, "benchmark_symbol": benchmark_symbol, "reason": "insufficient_aligned_bars"}

    s_rets = [series[i][1] / series[i - 1][1] - 1.0 for i in range(1, len(series))]
    b_rets = [series[i][2] / series[i - 1][2] - 1.0 for i in range(1, len(series))]
    ex_rets = [s - b for s, b in zip(s_rets, b_rets)]
    n, denom = len(s_rets), max(len(s_rets) - 1, 1)

    step_spans: list[int] = []
    cal_gaps: list[int] = []
    for i in range(1, len(series)):
        d_prev, d_cur = series[i - 1][0], series[i][0]
        if i == 1 and has_pre_baseline:
            step_spans.append(1)
        else:
            step_spans.append(eq_pos.get(d_cur, 0) - eq_pos.get(d_prev, 0))
        try:
            cal_gaps.append((date.fromisoformat(d_cur[:10]) - date.fromisoformat(d_prev[:10])).days)
        except ValueError:
            cal_gaps.append(999)
    daily_aligned = all(step == 1 for step in step_spans) and all(gap <= 15 for gap in cal_gaps)

    strat_total = (series[-1][1] / series[0][1] - 1.0) * 100.0
    bench_total = (series[-1][2] / series[0][2] - 1.0) * 100.0
    mean_s, mean_b, mean_ex = sum(s_rets) / n, sum(b_rets) / n, sum(ex_rets) / n

    if daily_aligned:
        var_b = sum((b - mean_b) ** 2 for b in b_rets) / denom
        beta = (sum((s - mean_s) * (b - mean_b) for s, b in zip(s_rets, b_rets)) / denom / var_b) if var_b > 0 else None
        alpha_ann = ((mean_s - beta * mean_b) * 252.0 * 100.0) if beta is not None else None
        te_ann = math.sqrt(sum((e - mean_ex) ** 2 for e in ex_rets) / denom) * math.sqrt(252.0) * 100.0
        ann_excess = mean_ex * 252.0 * 100.0
        info_ratio = _finite(ann_excess / te_ann, 4) if te_ann > 0 else None
    else:
        beta = alpha_ann = te_ann = ann_excess = info_ratio = None

    def _capture(pred) -> float | None:
        pairs = [(s, b) for s, b in zip(s_rets, b_rets) if pred(b)]
        b_pct = _compound_pct([b for _, b in pairs]) if pairs else None
        s_pct = _compound_pct([s for s, _ in pairs]) if pairs else None
        return _finite(s_pct / b_pct, 4) if s_pct is not None and b_pct and abs(b_pct) > 1e-9 else None

    result: dict[str, Any] = {
        "available": True,
        "benchmark_symbol": benchmark_symbol,
        "start_date": series[0][0],
        "end_date": series[-1][0],
        "aligned_days": n,
        "daily_aligned": daily_aligned,
        "strategy_return_pct": _finite(strat_total, 4),
        "benchmark_return_pct": _finite(bench_total, 4),
        "excess_return_pct": _finite(strat_total - bench_total, 4),
        "annualized_excess_return_pct": _finite(ann_excess, 4),
        "tracking_error_pct": _finite(te_ann, 4),
        "information_ratio": info_ratio,
        "beta": _finite(beta, 4),
        "alpha_annualized_pct": _finite(alpha_ann, 4),
        "up_capture": _capture(lambda b: b > 0),
        "down_capture": _capture(lambda b: b < 0),
    }
    if not daily_aligned:
        result["frequency_note"] = (
            "Benchmark dates are sparse relative to strategy bars; annualized and regression metrics omitted"
        )
    return result


def compute_bias_checks(
    bars: list[dict[str, Any]],
    folds: list[dict[str, Any]],
    cost_sensitivity_by_strategy: dict[str, dict[str, Any]],
    yearly_by_strategy: dict[str, list[dict[str, Any]]],
    *,
    rejected_strategies: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    """Run deterministic bias and fragility checks on walk-forward and full-window results."""
    checks: list[dict[str, Any]] = []

    def add(code: str, status: str, detail: str) -> None:
        checks.append({"code": code, "status": status, "detail": detail})

    if rejected_strategies:
        add(
            "lookahead_execution",
            "warn",
            f"Rejected candidate(s) with invalid structure or non-next_open execution: {', '.join(sorted(rejected_strategies))}",
        )
    else:
        add("lookahead_execution", "pass", "All candidates enforced next_open execution without same-bar close fills")

    # 1. Annualized in-sample vs out-of-sample decay (strictly paired per fold)
    is_ann, oos_ann, selected_names, oos_trades = [], [], [], 0
    for fold in folds:
        sel = fold.get("selected")
        if sel:
            selected_names.append(sel)
        is_val = None
        for cand in fold.get("candidates") or []:
            if cand.get("name") == sel and "error" not in cand:
                val = (cand.get("metrics") or {}).get("annual_return")
                if not isinstance(val, bool) and isinstance(val, (int, float)) and math.isfinite(val):
                    is_val = float(val)
        oos = fold.get("out_of_sample") or {}
        oos_val = None
        if "error" not in oos:
            metrics = oos.get("metrics") or {}
            val = metrics.get("annual_return")
            if not isinstance(val, bool) and isinstance(val, (int, float)) and math.isfinite(val):
                oos_val = float(val)
            if not isinstance(metrics.get("total_trades"), bool) and isinstance(metrics.get("total_trades"), int):
                oos_trades += metrics["total_trades"]
        if is_val is not None and oos_val is not None:
            is_ann.append(is_val)
            oos_ann.append(oos_val)

    if is_ann and oos_ann:
        mean_is, mean_oos = sum(is_ann) / len(is_ann), sum(oos_ann) / len(oos_ann)
        decayed = mean_is > 0 and (mean_oos <= 0 or mean_oos < mean_is * 0.5)
        add(
            "in_sample_vs_oos_decay",
            "warn" if decayed else "pass",
            f"Mean annualized training return {mean_is * 100:.2f}% vs out-of-sample {mean_oos * 100:.2f}%",
        )
    else:
        add("in_sample_vs_oos_decay", "unverifiable", "No valid paired training/out-of-sample fold metrics")

    # 2. Small out-of-sample trade count
    add(
        "small_sample_trades",
        "warn" if oos_trades < 5 else "pass",
        f"{oos_trades} closed out-of-sample trades across {len(folds)} fold(s)"
        + (" (< 5; low reliability)" if oos_trades < 5 else ""),
    )

    # 3. Parameter selection stability across folds
    if len(selected_names) >= 2:
        switches = sum(1 for a, b in zip(selected_names, selected_names[1:]) if a != b)
        transitions = len(selected_names) - 1
        add(
            "parameter_selection_instability",
            "warn" if switches / transitions > 0.5 else "pass",
            f"Selected candidate changed in {switches}/{transitions} fold transitions",
        )

    # 4. Single-year positive return concentration
    concentrated = []
    for name, years in yearly_by_strategy.items():
        if len(years) < 2:
            continue
        pos = [y for y in years if (y.get("return_pct") or 0) > 0]
        total_pos = sum(y["return_pct"] for y in pos)
        if total_pos > 0:
            top = max(pos, key=lambda y: y["return_pct"])
            if top["return_pct"] / total_pos > 0.7:
                concentrated.append(f"{name} ({top['year']}={top['return_pct']:.2f}%)")
    add(
        "single_year_concentration",
        "warn" if concentrated else "pass",
        f"Single calendar year contributes >70% of positive returns: {', '.join(concentrated)}"
        if concentrated
        else "No multi-year strategy concentrates >70% of positive returns in a single year",
    )

    # 5. Cost fragility (metrics.total_return is a decimal ratio)
    fragile = []
    compared_cost = 0
    for name, cs in cost_sensitivity_by_strategy.items():
        valid = [s for s in cs.get("scenarios") or [] if "error" not in s and s.get("total_return") is not None]
        if len(valid) >= 2:
            compared_cost += 1
            base_ret, worst_ret = valid[0]["total_return"], valid[-1]["total_return"]
            if base_ret > 0 and (worst_ret <= 0 or worst_ret < base_ret * 0.5):
                fragile.append(
                    f"{name} ({valid[0]['multiplier']}x={base_ret * 100:.2f}% -> {valid[-1]['multiplier']}x={worst_ret * 100:.2f}%)"
                )
    if compared_cost == 0:
        add(
            "cost_fragility",
            "unverifiable",
            "Need at least 2 valid cost multiplier scenarios to assess cost fragility",
        )
    else:
        add(
            "cost_fragility",
            "warn" if fragile else "pass",
            f"Returns degrade >50% or turn negative under higher costs: {', '.join(fragile)}"
            if fragile
            else "Tested cost multipliers did not flip or halve positive full-window returns",
        )

    # 6. Calendar gap / missing trading dates (> 10 calendar days)
    parsed = [date.fromisoformat(str(b["date"])[:10]) for b in bars]
    gaps = [
        f"{a.isoformat()}..{b.isoformat()} ({(b - a).days}d)" for a, b in zip(parsed, parsed[1:]) if (b - a).days > 10
    ]
    add(
        "missing_trading_dates",
        "warn" if gaps else "pass",
        f"Detected {len(gaps)} calendar gap(s) > 10 days: {', '.join(gaps[:3])}"
        if gaps
        else "No calendar gaps > 10 days detected",
    )

    # 7. Survivorship bias
    add(
        "survivorship_bias",
        "unverifiable",
        "Point-in-time constituent membership and delisted symbols cannot be verified from input bars alone",
    )
    return checks
