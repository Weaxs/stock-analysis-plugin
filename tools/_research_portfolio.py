"""Stateless research: portfolio."""

import math
from decimal import ROUND_DOWN
from fractions import Fraction

from _research_inputs import (
    display_symbol,
    exact_value,
    fraction_to_json_number,
    fraction_value,
    history_returns,
    integer,
    number,
    positive,
    prices,
    rows,
    text,
)


def position_size(p):
    equity = positive(p["equity"], "equity")
    cash = number(p["cash"], "cash", 0, equity)
    entry = positive(p["entry_price"], "entry_price")
    stop = positive(p["stop_price"], "stop_price")
    if stop >= entry:
        raise ValueError("long position requires stop_price < entry_price")
    risk = number(p["risk_fraction"], "risk_fraction", 0, 1)
    cap = number(p.get("max_position_fraction", 1), "max_position_fraction", 0, 1)
    lot = integer(p["lot_size"], "lot_size", 1, 1000000)
    fee = number(p.get("fee_rate", 0), "fee_rate", 0, 0.1)
    slip = number(p.get("slippage_rate", 0), "slippage_rate", 0, 0.1)
    buy = entry * (1 + slip) * (1 + fee)
    sell = stop * (1 - slip) * (1 - fee)
    loss = buy - sell
    limits = {
        "risk": math.floor(equity * risk / loss / lot) * lot,
        "cash": math.floor(cash / buy / lot) * lot,
        "position": math.floor(equity * cap / buy / lot) * lot,
    }
    quantity = min(limits.values())
    return {
        "quantity": quantity,
        "risk_budget": equity * risk,
        "cash_required": round(quantity * buy, 6),
        "planned_loss": round(quantity * loss, 6),
        "position_fraction": quantity * buy / equity,
        "limits": limits,
        "binding_constraints": [key for key, value in limits.items() if value == quantity],
        "warnings": [
            "Long-only scenario; stop fills are not guaranteed. Rates exclude unprovided taxes/minimum fees; all amounts must share one currency."
        ],
    }


def shock_map(value, key, spellings=None):
    result = {}
    for row in rows(value, f"{key}_shocks", 0):
        label = display_symbol(row[key], spellings) if spellings is not None else text(row[key], key)
        if label in result:
            raise ValueError(f"duplicate {key} shock")
        result[label] = number(row["shock"], "shock", -1, 1)
    return result


def stress(scenarios, positions, cash, base, spellings):
    results = []
    names = set()
    known = {
        "symbol": {row["symbol"] for row in positions},
        "sector": {row["sector"] for row in positions},
        "currency": {row["currency"] for row in positions},
    }
    for scenario in rows(scenarios, "stress_scenarios", 1, 20):
        if set(scenario) - {"name", "market_shock", "sector_shocks", "symbol_shocks", "currency_shocks"}:
            raise ValueError("unknown stress scenario field")
        name = text(scenario["name"], "stress scenario name")
        if name in names:
            raise ValueError("duplicate stress scenario name")
        names.add(name)
        market = number(scenario.get("market_shock", 0), "market_shock", -1, 1)
        sectors = shock_map(scenario.get("sector_shocks", []), "sector")
        symbols = shock_map(scenario.get("symbol_shocks", []), "symbol", spellings)
        currencies = shock_map(scenario.get("currency_shocks", []), "currency")
        if base in currencies:
            raise ValueError("base currency cannot be shocked against itself")
        for key, values in (("sector", sectors), ("symbol", symbols), ("currency", currencies)):
            if not set(values) <= known[key]:
                raise ValueError(f"stress scenario contains unknown {key}")
        rows_after, before_values, after_values, pnl_values = [], [], [], []
        for row in positions:
            symbol = row["symbol"]
            asset = symbols.get(symbol, sectors.get(row["sector"], market))
            fx = currencies.get(row["currency"], 0)
            before_value = fraction_value(row["value_base"])
            combined_shock = fraction_value(asset) + fraction_value(fx) + fraction_value(asset) * fraction_value(fx)
            pnl = before_value * combined_shock
            after = before_value + pnl
            before_values.append(before_value)
            after_values.append(after)
            pnl_values.append(pnl)
            rows_after.append(
                {
                    "symbol": symbol,
                    "asset_shock": asset,
                    "fx_shock": fx,
                    "value_before": fraction_to_json_number(before_value),
                    "value_after": fraction_to_json_number(after),
                    "pnl_base": fraction_to_json_number(pnl),
                }
            )
        before_total = fraction_value(cash) + sum(before_values, Fraction(0))
        after_total = fraction_value(cash) + sum(after_values, Fraction(0))
        pnl_total = sum(pnl_values, Fraction(0))
        results.append(
            {
                "name": name,
                "equity_before": fraction_to_json_number(before_total),
                "equity_after": fraction_to_json_number(after_total),
                "pnl_base": fraction_to_json_number(pnl_total),
                "return_pct": fraction_to_json_number(pnl_total / before_total * 100) if before_total else None,
                "positions": rows_after,
            }
        )
    return results


def currency_rates(p, base):
    rates = {base: 1}
    for row in rows(p.get("fx_rates", []), "fx_rates", 0):
        currency = text(row["currency"], "currency")
        if currency in rates:
            raise ValueError("duplicate/base FX currency")
        rates[currency] = positive(row["rate"], "rate")
    return rates


def portfolio(p):
    spellings = {}
    base = text(p["base_currency"], "base_currency")
    cash = number(p["cash"], "cash", 0)

    rates = currency_rates(p, base)
    positions = []
    currencies, sectors = {}, {}
    seen, dates = set(), set()
    pnl, stop_risk = 0, 0
    pnl_complete = stop_complete = True
    for row in rows(p["positions"], "positions"):
        symbol = display_symbol(row["symbol"], spellings)
        if symbol in seen:
            raise ValueError("aggregate duplicate positions before analysis")
        seen.add(symbol)
        currency = text(row["currency"], "currency")
        rate = rates[currency]
        quantity = positive(row["quantity"], "quantity")
        price = positive(row["price"], "price")
        local_value = fraction_value(price) * fraction_value(quantity)
        value = local_value * fraction_value(rate)
        cost = positive(row["cost"], "cost") if row.get("cost") is not None else None
        stop = positive(row["stop_price"], "stop_price") if row.get("stop_price") is not None else None
        pnl_complete &= cost is not None
        stop_complete &= stop is not None
        if cost is not None:
            pnl += (fraction_value(price) - fraction_value(cost)) * fraction_value(quantity) * fraction_value(rate)
        if stop is not None:
            stop_risk += (
                max(fraction_value(price) - fraction_value(stop), Fraction(0))
                * fraction_value(quantity)
                * fraction_value(rate)
            )
        sector = text(row.get("sector", "unknown"), "sector")
        sectors.setdefault(sector, []).append(value)
        currencies.setdefault(currency, []).append(value)
        dates.add(text(row.get("as_of", "unknown"), "as_of"))
        positions.append({"symbol": symbol, "currency": currency, "sector": sector, "value_base": value})
    equity = fraction_value(cash) + sum((fraction_value(row["value_base"]) for row in positions), Fraction(0))
    for row in positions:
        row["weight"] = row["value_base"] / equity
    currencies = {
        key: sum((fraction_value(item) for item in values), Fraction(0)) for key, values in currencies.items()
    }
    sectors = {key: sum((fraction_value(item) for item in values), Fraction(0)) for key, values in sectors.items()}
    currencies[base] = currencies.get(base, Fraction(0)) + fraction_value(cash)

    correlations = []
    histories = {}
    valid_dates = set()
    for row in rows(p.get("histories", []), "histories", 0):
        symbol = display_symbol(row["symbol"], spellings)
        if symbol not in seen or symbol in histories:
            raise ValueError("history symbol must match a unique position")
        histories[symbol] = prices(row["prices"], valid_dates)
    symbols = list(histories)
    returns_cache = {}
    history_data = {}
    if len(symbols) > 1:
        import numpy as np

        ordinal_cache = {}

        def _fast_return_stats(price_values):
            # Use float64 directly only when prices and returns are well-conditioned;
            # extreme magnitudes, huge integers, or tight cancellation fall back to exact Fraction.
            floats = []
            for v in price_values:
                if isinstance(v, int) and abs(v) >= (1 << 50):
                    return None
                f = float(v)
                if not (1e-100 < f < 1e100):
                    return None
                floats.append(f)
            arr = np.asarray(floats, dtype=np.float64)
            rets = (arr[1:] - arr[:-1]) / arr[:-1]
            if not np.isfinite(rets).all():
                return None
            max_abs_ret = float(np.max(np.abs(rets)))
            center = float(rets[0])
            devs = rets - center
            scale = float(np.max(np.abs(devs)))
            if not (1e-6 <= scale <= 1e6) or scale < 1e-6 * max(1.0, max_abs_ret):
                return None
            raw_vector = devs / scale
            centered = raw_vector - raw_vector.mean()
            norm = float(np.linalg.norm(centered))
            if not math.isfinite(norm) or norm <= float(np.max(np.abs(raw_vector))) * 1e-6:
                return None
            return center, scale, raw_vector, centered, norm, max(1.0, max_abs_ret / scale)

        for history in histories.values():
            days = list(history)
            cal_key = tuple(days)
            ordinals = ordinal_cache.get(cal_key)
            if ordinals is None:
                ordinals = np.array(days, dtype="datetime64[D]").astype(np.int64)
                ordinal_cache[cal_key] = ordinals
            fast = _fast_return_stats(history.values())
            if fast is not None:
                center, scale, raw_vector, centered, norm, noise_scale = fast
                exact_ready = False
            else:
                values = history_returns(history, days, returns_cache)
                center = values[0]
                deviations = [value - center for value in values]
                scale = max((abs(value) for value in deviations), default=0)
                raw_vector = np.array([float(value / scale) if scale else 0.0 for value in deviations])
                centered = raw_vector - raw_vector.mean()
                norm = float(np.linalg.norm(centered))
                noise_scale = 0.0
                exact_ready = True
            history_data[id(history)] = {
                "days": days,
                "cal_key": cal_key,
                "ordinals": ordinals,
                "center": center,
                "scale": scale,
                "raw": raw_vector,
                "centered": centered,
                "norm": norm,
                "noise_scale": noise_scale,
                "exact_ready": exact_ready,
            }

        def scaled_vector(history, indices):
            data = history_data[id(history)]
            days = data["days"]
            if len(indices) == len(days):
                return data["centered"], data["norm"]

            def exact_common_vector():
                values = history_returns(history, [days[index] for index in indices], returns_cache)
                center = values[0]
                deviations = [value - center for value in values]
                scale = max((abs(value) for value in deviations), default=0)
                vector = np.array([float(value / scale) if scale else 0.0 for value in deviations])
                vector -= vector.mean()
                return vector, np.linalg.norm(vector)

            center, scale = data["center"], data["scale"]
            if scale == 0 or scale > 1000000 or scale < Fraction(1, 1000000):
                return exact_common_vector()
            subset = data["raw"][indices[1:] - 1].copy()
            center_exact = center if data["exact_ready"] else fraction_value(center)
            scale_exact = scale if data["exact_ready"] else fraction_value(scale)
            for index in np.flatnonzero(np.diff(indices) != 1):
                gap = history_returns(history, [days[indices[index]], days[indices[index + 1]]], returns_cache)[0]
                try:
                    gap_value = float((gap - center_exact) / scale_exact)
                except OverflowError:
                    return exact_common_vector()
                if not math.isfinite(gap_value):
                    return exact_common_vector()
                subset[index] = gap_value
            if np.all(subset == subset[0]):
                return exact_common_vector()
            pre_demean_max_abs = float(np.max(np.abs(subset)))
            subset -= subset.mean()
            if not np.isfinite(subset).all():
                return exact_common_vector()
            norm = np.linalg.norm(subset)
            noise_floor = max(
                pre_demean_max_abs * 1e-12,
                data["noise_scale"] * math.sqrt(len(subset)) * 1e-11,
            )
            if norm <= noise_floor or not math.isfinite(norm):
                return exact_common_vector()
            return subset, norm

        # Precompute correlation matrices for groups sharing the exact same date calendar via one BLAS GEMM.
        groups = {}
        for sym in symbols:
            cal_key = history_data[id(histories[sym])]["cal_key"]
            groups.setdefault(cal_key, []).append(sym)
        shared_corrs = {}
        for cal_key, group_syms in groups.items():
            if len(group_syms) < 2 or len(cal_key) < 4:
                continue
            unit_rows = []
            valid_mask = []
            for sym in group_syms:
                data = history_data[id(histories[sym])]
                if data["norm"]:
                    unit_rows.append(data["centered"] / data["norm"])
                    valid_mask.append(True)
                else:
                    unit_rows.append(np.zeros_like(data["centered"]))
                    valid_mask.append(False)
            matrix = np.vstack(unit_rows)
            dot_matrix = np.clip(matrix @ matrix.T, -1.0, 1.0)
            sample_count = len(cal_key) - 1
            for gi, sym_a in enumerate(group_syms):
                va = valid_mask[gi]
                for gj in range(gi + 1, len(group_syms)):
                    corr_val = float(dot_matrix[gi, gj]) if (va and valid_mask[gj]) else None
                    shared_corrs[(sym_a, group_syms[gj])] = (corr_val, sample_count)

        def correlation_row(pair):
            a, b = pair
            pre = shared_corrs.get(pair)
            if pre is not None:
                return {"symbols": [a, b], "correlation": pre[0], "return_samples": pre[1]}
            _, a_indices, b_indices = np.intersect1d(
                history_data[id(histories[a])]["ordinals"],
                history_data[id(histories[b])]["ordinals"],
                assume_unique=True,
                return_indices=True,
            )
            corr = None
            if len(a_indices) >= 4:
                x, x_norm = scaled_vector(histories[a], a_indices)
                y, y_norm = scaled_vector(histories[b], b_indices)
                if x_norm and y_norm:
                    correlation = float(np.dot(x, y) / (x_norm * y_norm))
                    corr = max(-1.0, min(1.0, correlation))
            return {"symbols": [a, b], "correlation": corr, "return_samples": max(len(a_indices) - 1, 0)}

        pairs = [(a, b) for i, a in enumerate(symbols) for b in symbols[i + 1 :]]
        correlations = [correlation_row(pair) for pair in pairs]
    warnings = [
        "Price P&L uses current FX, excludes historical FX P&L, fees and distributions; stop risk is a scenario, not a guaranteed loss limit.",
        "Correlations use local-price returns on common dates, exclude FX, and do not forecast future dependence.",
    ]
    if len(dates) != 1 or "unknown" in dates:
        warnings.append("Position valuation timestamps are missing or differ")
    result = {
        "base_currency": base,
        "total_equity": fraction_to_json_number(equity),
        "cash_weight": fraction_to_json_number(fraction_value(cash) / equity),
        "positions": positions,
        "price_pnl_base": pnl if pnl_complete else None,
        "stop_loss_risk_base": stop_risk if stop_complete else None,
        "currency_exposure": {k: v / equity for k, v in currencies.items()},
        "sector_exposure": {k: v / equity for k, v in sectors.items()},
        "position_hhi": sum(row["weight"] ** 2 for row in positions),
        "correlations": correlations,
        "warnings": warnings,
    }
    rolling_win = (
        integer(p["rolling_window"], "rolling_window", 5, 252) if p.get("rolling_window") is not None else None
    )
    down_thresh = (
        number(p["downside_threshold"], "downside_threshold", -0.5, 0.0)
        if p.get("downside_threshold") is not None
        else 0.0
    )
    bench_prices = None
    if p.get("benchmark_history") is not None:
        bh = p["benchmark_history"]
        if not isinstance(bh, dict) or "prices" not in bh:
            raise ValueError("benchmark_history must be an object with prices")
        bench_prices = prices(bh["prices"], valid_dates)

    if len(symbols) > 1:
        from _research_events_risk import (
            compute_downside_correlations,
            compute_risk_contribution,
            compute_rolling_correlations,
        )

        risk_contrib = compute_risk_contribution(histories, positions)
        if risk_contrib is not None:
            result["risk_contribution"] = risk_contrib
            if risk_contrib["missing_symbols"]:
                warnings.append(
                    "Risk contribution covers only positions with histories on common dates; uncovered positions are listed in risk_contribution.missing_symbols."
                )
        if rolling_win is not None:
            result["rolling_correlations"] = compute_rolling_correlations(histories, rolling_win)
        if p.get("downside_threshold") is not None or bench_prices is not None or rolling_win is not None:
            result["downside_correlations"] = compute_downside_correlations(
                histories, positions, threshold=down_thresh, benchmark_prices=bench_prices
            )
    if p.get("style_exposures") is not None:
        from _research_events_risk import compute_style_exposure

        def style_label(value, key):
            return display_symbol(value, spellings) if key == "symbol" else text(value, key)

        result["style_exposure"] = compute_style_exposure(p["style_exposures"], positions, style_label, number)
    if "stress_scenarios" in p:
        result["stress_tests"] = stress(p["stress_scenarios"], positions, cash, base, spellings)
        warnings.append(
            "Stress scenarios are deterministic what-if calculations, not forecasts; symbol shocks override sector shocks, then market shock, and FX shocks compound separately."
        )
    return result


def lot_parts(value, lot, divisor=1):
    """Return the exact-ratio ideal quantity and its lot-floor without binary boundary drift."""
    exact = fraction_value(value) / fraction_value(divisor)
    return exact, int(exact / lot) * lot


def rebalance(p):
    spellings = {}
    base = text(p["base_currency"], "base_currency")
    cash = number(p["cash"], "cash", 0)
    rates = currency_rates(p, base)
    fee = number(p.get("fee_rate", 0), "fee_rate", 0, 0.1)
    slip = number(p.get("slippage_rate", 0), "slippage_rate", 0, 0.1)
    turnover_limit = (
        number(p["max_turnover_fraction"], "max_turnover_fraction", 0) if "max_turnover_fraction" in p else None
    )
    current, dates = {}, set()
    for row in rows(p["positions"], "positions", 0):
        symbol = display_symbol(row["symbol"], spellings)
        if symbol in current:
            raise ValueError("duplicate current position")
        currency = text(row["currency"], "currency")
        as_of = text(row.get("as_of", "unknown"), "as_of")
        current[symbol] = {
            "symbol": symbol,
            "quantity": positive(row["quantity"], "quantity"),
            "price": positive(row["price"], "price"),
            "currency": currency,
            "sector": text(row.get("sector", "unknown"), "sector"),
            "as_of": as_of,
        }
        dates.add(as_of)
    targets = {}
    for row in rows(p["targets"], "targets", 1):
        symbol = display_symbol(row["symbol"], spellings)
        if symbol in targets:
            raise ValueError("duplicate rebalance target")
        old = current.get(symbol, {})
        weight = number(row["weight"], "target weight", 0, 1)
        currency = text(row.get("currency", old.get("currency")), "currency")
        as_of = text(row.get("as_of", old.get("as_of", "unknown")), "as_of")
        targets[symbol] = {
            "symbol": symbol,
            "weight": weight,
            "price": positive(row.get("price", old.get("price")), "price"),
            "currency": currency,
            "rate": rates[currency],
            "sector": text(row.get("sector", old.get("sector", "unknown")), "sector"),
            "as_of": as_of,
            "lot_size": integer(row["lot_size"], "lot_size", 1)
            if "lot_size" in row or exact_value(weight) > 0
            else None,
        }
        dates.add(as_of)
    if sum((fraction_value(row["weight"]) for row in targets.values()), Fraction(0)) > 1:
        raise ValueError("target weights must sum to at most 1")
    for symbol, old in current.items():
        if symbol not in targets:
            old["rate"] = rates[old["currency"]]
            targets[symbol] = {**old, "weight": 0, "lot_size": None}
    equity_fraction = fraction_value(cash) + sum(
        (
            fraction_value(current[symbol]["quantity"])
            * fraction_value(targets[symbol]["price"])
            * fraction_value(targets[symbol]["rate"])
            for symbol in current
        ),
        Fraction(0),
    )
    for row in targets.values():
        row["unit_value"] = fraction_value(row["price"]) * fraction_value(row["rate"])
        if exact_value(row["weight"]) == 0:
            row["ideal_quantity"] = row["target_quantity"] = 0
            continue
        positive(equity_fraction * fraction_value(row["weight"]), "target value")
        positive(row["unit_value"], "target unit value")
        row["ideal_quantity"], row["target_quantity"] = lot_parts(
            fraction_value(equity_fraction) * fraction_value(row["weight"]), row["lot_size"], row["unit_value"]
        )
        if row["target_quantity"] == 0:
            raise ValueError("positive target weight is below one lot")

    sells, buys, unfilled = [], [], []
    for symbol, row in sorted(targets.items()):
        held = current.get(symbol, {}).get("quantity", 0)
        raw_delta = row["ideal_quantity"] - fraction_value(held)
        side = "buy" if raw_delta > 0 else "sell"
        raw_desired = abs(raw_delta)
        if raw_desired == 0:
            quantity = 0
        elif side == "sell" and exact_value(row["weight"]) == 0:
            quantity = fraction_value(held)
        else:
            _, quantity = lot_parts(raw_desired, row["lot_size"])
        if raw_desired - fraction_value(quantity) > 0:
            unfilled.append(
                {
                    "symbol": symbol,
                    "side": "buy" if raw_delta > 0 else "sell",
                    "quantity": fraction_to_json_number(raw_desired - fraction_value(quantity), rounding=ROUND_DOWN),
                    "reason": "lot_rounding",
                }
            )
        if quantity:
            order = {
                "symbol": symbol,
                "side": side,
                "quantity": quantity,
                "requested_quantity": quantity,
                "lot_size": row["lot_size"],
                "price": row["price"],
                "currency": row["currency"],
                "unit_value": row["unit_value"],
            }
            (buys if side == "buy" else sells).append(order)

    def cash_flow(order):
        gross = fraction_value(order["quantity"]) * fraction_value(order["unit_value"])
        if order["side"] == "sell":
            return gross * (1 - fraction_value(slip)) * (1 - fraction_value(fee))
        return -gross * (1 + fraction_value(slip)) * (1 + fraction_value(fee))

    available = fraction_value(cash) + sum((cash_flow(order) for order in sells), Fraction(0))
    desired_buy_cost = -sum((cash_flow(order) for order in buys), Fraction(0))
    cash_limited = desired_buy_cost > available
    if cash_limited and desired_buy_cost:
        scale = max(Fraction(0), available / desired_buy_cost)
        for order in buys:
            _, quantity = lot_parts(order["requested_quantity"] * scale, order["lot_size"])
            if quantity < order["requested_quantity"]:
                unfilled.append(
                    {
                        "symbol": order["symbol"],
                        "side": "buy",
                        "quantity": order["requested_quantity"] - quantity,
                        "reason": "cash",
                    }
                )
            order["quantity"] = quantity
    gross = sum(
        (fraction_value(order["quantity"]) * fraction_value(order["unit_value"]) for order in sells + buys),
        Fraction(0),
    )
    if equity_fraction == 0 and gross:
        raise ValueError("turnover requires positive equity")
    gross_fraction = gross / equity_fraction if equity_fraction else Fraction(0)
    if turnover_limit is not None and gross_fraction > fraction_value(turnover_limit):
        return {
            "error": "Rebalance exceeds max_turnover_fraction",
            "error_code": "turnover_limit_exceeded",
            "required_turnover_fraction": fraction_to_json_number(gross_fraction),
            "max_turnover_fraction": turnover_limit,
        }

    post_quantities = {symbol: fraction_value(row["quantity"]) for symbol, row in current.items()}
    for order in sells + buys:
        change = order["quantity"] * (1 if order["side"] == "buy" else -1)
        post_quantities[order["symbol"]] = post_quantities.get(order["symbol"], 0) + change
    cash_after = available + sum((cash_flow(order) for order in buys), Fraction(0))
    if cash_after < 0:
        raise ValueError("rebalance cash reconciliation failed")
    positions_after = []
    for symbol, row in sorted(targets.items()):
        quantity = post_quantities.get(symbol, 0)
        if quantity <= 0:
            continue
        positions_after.append(
            {
                "symbol": symbol,
                "quantity": fraction_to_json_number(quantity),
                "price": row["price"],
                "currency": row["currency"],
                "sector": row["sector"],
                "as_of": row["as_of"],
                "target_weight": row["weight"],
                "value_base": fraction_value(quantity) * row["unit_value"],
            }
        )
    equity_after = cash_after + sum((row["value_base"] for row in positions_after), Fraction(0))
    for row in positions_after:
        row["weight"] = fraction_to_json_number(row["value_base"] / equity_after)
        row["value_base"] = fraction_to_json_number(row["value_base"])
    orders = []
    for order in sells + buys:
        if not order["quantity"]:
            continue
        orders.append(
            {
                "symbol": order["symbol"],
                "side": order["side"],
                "quantity": fraction_to_json_number(order["quantity"]),
                "reference_price": order["price"],
                "currency": order["currency"],
                "lot_size": order["lot_size"],
                "estimated_value_base": fraction_to_json_number(
                    fraction_value(order["quantity"]) * fraction_value(order["unit_value"])
                ),
                "estimated_cash_flow_base": fraction_to_json_number(cash_flow(order)),
            }
        )
    warnings = [
        "Reference-price plan only; sells are ordered before buys. Actual fills, unprovided taxes/minimum fees, settlement and liquidity require confirmation."
    ]
    if len(dates) != 1 or "unknown" in dates:
        warnings.append("Position and target valuation timestamps are missing or differ")
    if cash_limited:
        warnings.append("Cash was insufficient for all target buys; buy quantities were reduced proportionally by lot")
    return {
        "base_currency": base,
        "initial_equity": fraction_to_json_number(equity_fraction),
        "equity_after": fraction_to_json_number(equity_after),
        "cash_after": fraction_to_json_number(cash_after),
        "cash_weight_after": fraction_to_json_number(cash_after / equity_after) if equity_after else None,
        "gross_turnover_fraction": fraction_to_json_number(gross_fraction),
        "turnover_basis": "gross reference buy plus sell value / initial equity",
        "estimated_cost_base": fraction_to_json_number(equity_fraction - equity_after),
        "cash_limited": cash_limited,
        "orders": orders,
        "unfilled": unfilled,
        "positions_after": positions_after,
        "warnings": warnings,
    }


def comparison(p):
    """Use identical observed dates for every line and every correlation cell."""
    from itertools import combinations

    from _research_events_risk import _safe_pearson

    raw = p["histories"]
    if not isinstance(raw, dict) or not 2 <= len(raw) <= 6:
        raise ValueError("select two to six histories")
    spellings = {}
    histories = {display_symbol(symbol, spellings): prices(points) for symbol, points in raw.items()}
    if len(histories) != len(raw):
        raise ValueError("duplicate instrument")
    dates = sorted(set.intersection(*(set(h) for h in histories.values())))[-30:]
    series, correlations = {}, []
    if len(dates) >= 2:
        for symbol, history in histories.items():
            series[symbol] = [number(history[d] / history[dates[0]] * 100, "index") for d in dates]
        # Preserve constant nonzero returns through division before converting to floats.
        returns = {s: [float(r) for r in history_returns(h, dates, {})] for s, h in histories.items()}
        for a, b in combinations(returns, 2):
            x, y = returns[a], returns[b]
            correlations.append({"symbols": [a, b], "correlation": _safe_pearson(x, y), "samples": len(x)})
    return {"dates": dates, "series": series, "correlations": correlations}
