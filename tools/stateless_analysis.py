#!/usr/bin/env python3
"""Explicit-input research calculations. No account, watchlist or history storage."""

import json
import math
import sys
from copy import deepcopy
from datetime import date
from decimal import ROUND_DOWN, Decimal, localcontext
from difflib import SequenceMatcher
from fractions import Fraction
from pathlib import Path

_TOOLS_DIR = str(Path(__file__).resolve().parent)
if _TOOLS_DIR not in sys.path:
    sys.path.insert(0, _TOOLS_DIR)

from _stock_codes import _canonical_symbol, detect_market  # noqa: E402
from _subproc import JsonArgumentParser, json_safe, utf8_stdio  # noqa: E402


class RawNumber(float):
    def __new__(cls, value):
        instance = super().__new__(cls, value)
        instance.raw = value
        return instance

    def __str__(self):
        return self.raw

    def __repr__(self):
        return self.raw


class JsonExactNumber:
    def __init__(self, raw):
        self.raw = raw


def int_to_decimal(value):
    if value.bit_length() < 14000 or not hasattr(sys, "set_int_max_str_digits"):
        return str(value)
    previous = sys.get_int_max_str_digits()
    try:
        sys.set_int_max_str_digits(0)
        return str(value)
    finally:
        sys.set_int_max_str_digits(previous)


def json_dumps_exact(value, cache=None):
    cache = {} if cache is None else cache
    if isinstance(value, RawNumber):
        return value.raw
    if isinstance(value, JsonExactNumber):
        return value.raw
    if isinstance(value, Fraction):
        return json_dumps_exact(fraction_to_json_number(value), cache)
    if isinstance(value, dict):
        return (
            "{"
            + ",".join(
                f"{json.dumps(key, ensure_ascii=False)}:{json_dumps_exact(item, cache)}" for key, item in value.items()
            )
            + "}"
        )
    if isinstance(value, list):
        return "[" + ",".join(json_dumps_exact(item, cache) for item in value) + "]"
    if isinstance(value, int) and not isinstance(value, bool):
        if value not in cache:
            cache[value] = int_to_decimal(value)
        return cache[value]
    return json.dumps(value, ensure_ascii=False, allow_nan=False)


def fraction_value(value):
    if isinstance(value, RawNumber):
        raw = value.raw
        if "e" in raw or "E" in raw:
            mantissa, exponent_text = raw.lower().split("e", 1)
            exponent = int(exponent_text)
            sign = -1 if mantissa.startswith("-") else 1
            whole, _, fraction = mantissa.lstrip("+-").partition(".")
            digits = whole + fraction
            if len(digits) < 4000:
                numerator = int(digits or "0")
                denominator = 10 ** len(fraction)
                if exponent >= 0:
                    numerator *= 10**exponent
                else:
                    denominator *= 10**-exponent
                return sign * Fraction(numerator, denominator)
        if len(raw) < 4000 and raw.lstrip("-").isdigit():
            return Fraction(int(raw))
        return Fraction(Decimal(raw))
    if isinstance(value, str):
        return Fraction(Decimal(value))
    if isinstance(value, (int, Decimal, Fraction)):
        return Fraction(value)
    return Fraction(Decimal(str(value)))


def fraction_decimal_places(value):
    denominator = value.denominator
    twos = (denominator & -denominator).bit_length() - 1
    remainder = denominator >> twos
    if remainder == 1:
        return twos
    estimate = int(remainder.bit_length() / 2.321928094887362)
    for fives in range(max(0, estimate - 2), estimate + 3):
        if 5**fives == remainder:
            return max(twos, fives)
    return None


def number(value, name, minimum=None, maximum=None):
    if isinstance(value, RawNumber):
        exact = fraction_value(value)
        if (
            minimum is not None
            and exact < fraction_value(minimum)
            or maximum is not None
            and exact > fraction_value(maximum)
        ):
            raise ValueError(f"{name} outside allowed range")
        return value
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"{name} must be a finite number")
    if minimum is not None and value < minimum or maximum is not None and value > maximum:
        raise ValueError(f"{name} outside allowed range")
    return value


def exact_value(value):
    return fraction_value(value) if isinstance(value, RawNumber) else value


def positive(value, name):
    if isinstance(value, Fraction):
        if value <= 0:
            raise ValueError(f"{name} must be positive")
        return value
    value = number(value, name, minimum=0)
    if exact_value(value) == 0:
        raise ValueError(f"{name} must be positive")
    return value


def integer(value, name, minimum, maximum=None):
    value = number(value, name, minimum, maximum)
    if isinstance(value, RawNumber):
        exact = fraction_value(value)
        if exact.denominator != 1:
            raise ValueError(f"{name} must be an integer")
        return int(exact)
    if int(value) != value:
        raise ValueError(f"{name} must be an integer")
    return int(value)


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


def text(value, name):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be nonempty text")
    return value.strip()


def dcf(p):
    mode = p.get("mode", "dcf")
    if mode == "sotp":
        from _research_valuation_quality import compute_sotp

        return compute_sotp(p, text, number, positive)
    if mode != "dcf":
        raise ValueError("mode must be 'dcf' or 'sotp'")
    growth = p["revenue_growth"]
    years = len(growth) if isinstance(growth, list) else 0
    if not 1 <= years <= 10:
        raise ValueError("revenue_growth must contain 1..10 years")

    def series(name, minimum=None, maximum=None):
        values = p[name]
        if not isinstance(values, list) or len(values) != years:
            raise ValueError(f"{name} must match revenue_growth length")
        return [number(value, name, minimum, maximum) for value in values]

    growth = series("revenue_growth", -0.99, 10)
    margins = series("operating_margin", -10, 1)
    taxes = series("tax_rate", 0, 1)
    waccs = series("wacc", 0, 1)
    revenue = positive(p["base_revenue"], "base_revenue")
    sales_to_capital = positive(p["sales_to_capital"], "sales_to_capital")
    terminal_growth = number(p["terminal_growth"], "terminal_growth", -0.99, 1)
    terminal_wacc = number(p["terminal_wacc"], "terminal_wacc", 0, 1)
    terminal_roic = positive(p["terminal_roic"], "terminal_roic")
    shares = positive(p["diluted_shares"], "diluted_shares")

    # Percent-to-decimal conversions can move an equality by a few ulps.
    # At g = ROIC terminal FCFF is zero. At WACC = g the model is undefined.
    def snap_growth(rate):
        return terminal_roic if math.isclose(rate, terminal_roic, rel_tol=1e-14) else rate

    def valid_terminal(wacc_rate, growth_rate):
        return 0 <= wacc_rate <= 1 and -0.99 <= growth_rate <= min(1, terminal_roic) and wacc_rate - growth_rate > 1e-15

    terminal_growth = snap_growth(terminal_growth)
    if not valid_terminal(terminal_wacc, terminal_growth):
        raise ValueError("terminal_wacc must exceed terminal_growth and terminal_growth must not exceed terminal_roic")
    claims = {key: number(p.get(key, 0), key, 0) for key in ("cash", "debt", "minority_interests", "other_claims")}
    nonoperating = number(p.get("nonoperating_assets", 0), "nonoperating_assets", 0)
    reverse = p.get("reverse", False)
    if not isinstance(reverse, bool):
        raise ValueError("reverse must be boolean")
    if reverse:
        # In x = 1 + constant growth, year t revenue is base_revenue * x**t.
        terms = [[] for _ in range(years + 1)]
    projections, discount, pv_fcff = [], 1, 0
    for year, (rate, margin, tax, wacc) in enumerate(zip(growth, margins, taxes, waccs), 1):
        previous, revenue = revenue, revenue * (1 + rate)
        ebit = revenue * margin
        nopat = ebit * (1 - tax)
        reinvestment = (revenue - previous) / sales_to_capital
        fcff = nopat - reinvestment
        discount *= 1 + wacc
        present_value = fcff / discount
        if reverse:
            capital = p["base_revenue"] / sales_to_capital / discount
            terms[year - 1].append(capital)
            terms[year].extend((p["base_revenue"] * margin * (1 - tax) / discount, -capital))
        pv_fcff += present_value
        projections.append(
            {
                "year": year,
                "revenue": revenue,
                "ebit": ebit,
                "nopat": nopat,
                "reinvestment": reinvestment,
                "fcff": fcff,
                "discount_factor": 1 / discount,
                "present_value": present_value,
            }
        )

    def value(terminal_wacc_value, terminal_growth_value, final_revenue=revenue):
        terminal_nopat = final_revenue * (1 + terminal_growth_value) * margins[-1] * (1 - taxes[-1])
        reinvestment_rate = terminal_growth_value / terminal_roic
        terminal_fcff = terminal_nopat * (1 - reinvestment_rate)
        terminal_value = terminal_fcff / (terminal_wacc_value - terminal_growth_value)
        enterprise = pv_fcff + terminal_value / discount
        equity = enterprise + claims["cash"] + nonoperating - claims["debt"] - claims["minority_interests"]
        equity -= claims["other_claims"]
        return terminal_nopat, reinvestment_rate, terminal_fcff, terminal_value, enterprise, equity

    terminal_nopat, reinvestment_rate, terminal_fcff, terminal_value, enterprise, equity = value(
        terminal_wacc, terminal_growth
    )
    per_share = equity / shares
    price = p.get("current_price")
    if price is not None:
        price = positive(price, "current_price")

    def scenarios(rate, step):
        center = Decimal(str(rate))
        return float(center - step), rate, float(center + step)

    sensitivity = []
    for wacc_value in scenarios(terminal_wacc, Decimal("0.01")):
        for growth_value in scenarios(terminal_growth, Decimal("0.005")):
            growth_value = snap_growth(growth_value)
            valid = valid_terminal(wacc_value, growth_value)
            sensitivity.append(
                {
                    "terminal_wacc": wacc_value,
                    "terminal_growth": growth_value,
                    "value_per_share": value(wacc_value, growth_value)[5] / shares if valid else None,
                }
            )
    result = {
        "currency": text(p["currency"], "currency"),
        "units": text(p["units"], "units"),
        "valuation": {
            "enterprise_value": enterprise,
            "equity_value": equity,
            "value_per_share": per_share,
            "upside_pct": (per_share / price - 1) * 100 if price is not None else None,
            "pv_fcff": pv_fcff,
            "pv_terminal_value": terminal_value / discount,
            "terminal_value_pct": terminal_value / discount / enterprise * 100 if enterprise > 0 else None,
        },
        "projections": projections,
        "terminal": {
            "nopat": terminal_nopat,
            "reinvestment_rate": reinvestment_rate,
            "fcff": terminal_fcff,
            "value": terminal_value,
        },
        "sensitivity": sensitivity,
        "assumptions": {
            "model": "FCFF",
            "sales_to_capital": sales_to_capital,
            "terminal_growth": terminal_growth,
            "terminal_wacc": terminal_wacc,
            "terminal_roic": terminal_roic,
            "diluted_shares": shares,
            **claims,
            "nonoperating_assets": nonoperating,
        },
        "warnings": [
            "Input-driven valuation, not a forecast or trade signal. Amounts and shares must use one consistent currency and unit."
        ],
    }
    if reverse:
        if price is None:
            raise ValueError("reverse requires current_price")
        terms[0].extend(
            (
                claims["cash"],
                nonoperating,
                -claims["debt"],
                -claims["minority_interests"],
                -claims["other_claims"],
                -price * shares,
            )
        )
        terms[-1].append(value(terminal_wacc, terminal_growth, p["base_revenue"])[3] / discount)
        # Round cancellation noise against each coefficient's own inputs before root finding.
        coefficients = []
        for parts in terms:
            total = math.fsum(parts)
            coefficients.append(0.0 if abs(total) <= 8 * math.ulp(max(map(abs, parts))) else total)
        result["reverse_dcf"] = implied_growth(p, coefficients, price, years)
    return result


def implied_growth(p, coefficients, price, years):
    from numpy.polynomial import Polynomial

    rates = []
    for root in Polynomial(coefficients).roots():
        rate = float(root.real) - 1
        # A repeated real root can split into a near-real conjugate pair after rounding.
        if abs(root.imag) > 1e-6 * max(1, abs(root.real)) or not -0.990000001 <= rate <= 10.000000001:
            continue
        rate = min(10, max(-0.99, rate))
        check = dcf(dict(p, reverse=False, revenue_growth=[rate] * years))
        if not math.isclose(check["valuation"]["value_per_share"], price, rel_tol=1e-8):
            continue
        if not rates or abs(rate - rates[-1]) >= 1e-7:
            rates.append(rate)
    status = "unique" if len(rates) == 1 else "multiple" if rates else "no_solution"
    return {
        "status": status if any(coefficients) else "indeterminate",
        "growth_rates": rates,
        "years": years,
        "current_price": price,
        "growth_range": [-0.99, 10],
    }


def rows(value, name, minimum=1, maximum=100):
    if not isinstance(value, list) or not minimum <= len(value) <= maximum:
        raise ValueError(f"{name} has invalid row count")
    if not all(isinstance(row, dict) for row in value):
        raise ValueError(f"{name} must contain objects")
    return value


def prices(value, date_cache=None):
    result = {}
    for row in rows(value, "prices", 2, 20000):
        raw_date = row["date"]
        if date_cache is not None and isinstance(raw_date, str) and raw_date in date_cache:
            day = raw_date
        else:
            day = date.fromisoformat(raw_date).isoformat()
            if day != raw_date:
                raise ValueError("price dates must be unique YYYY-MM-DD")
            if date_cache is not None:
                date_cache.add(day)
        if day in result:
            raise ValueError("price dates must be unique YYYY-MM-DD")
        result[day] = positive(row["close"], "close")
    return dict(sorted(result.items()))


def history_returns(history, common, cache):
    state = cache.get(id(history))
    if state is None:
        state = {"previous": {}, "adjacent": {}}
        for previous, day in zip(history, list(history)[1:]):
            state["previous"][day] = previous
            state["adjacent"][day] = (
                fraction_value(history[day]) - fraction_value(history[previous])
            ) / fraction_value(history[previous])
        cache[id(history)] = state
    values = []
    for previous, day in zip(common, common[1:]):
        if state["previous"].get(day) == previous:
            values.append(state["adjacent"][day])
        else:
            values.append(
                (fraction_value(history[day]) - fraction_value(history[previous])) / fraction_value(history[previous])
            )
    return values


def shock_map(value, key):
    result = {}
    for row in rows(value, f"{key}_shocks", 0):
        label = text(row[key], key)
        if label in result:
            raise ValueError(f"duplicate {key} shock")
        result[label] = number(row["shock"], "shock", -1, 1)
    return result


def stress(scenarios, positions, cash, base):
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
        symbols = shock_map(scenario.get("symbol_shocks", []), "symbol")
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
    base = text(p["base_currency"], "base_currency")
    cash = number(p["cash"], "cash", 0)

    rates = currency_rates(p, base)
    positions = []
    currencies, sectors = {}, {}
    seen, dates = set(), set()
    pnl, stop_risk = 0, 0
    pnl_complete = stop_complete = True
    for row in rows(p["positions"], "positions"):
        symbol = text(row["symbol"], "symbol")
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
        if row["symbol"] not in seen or row["symbol"] in histories:
            raise ValueError("history symbol must match a unique position")
        histories[row["symbol"]] = prices(row["prices"], valid_dates)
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

        result["style_exposure"] = compute_style_exposure(p["style_exposures"], positions, text, number)
    if "stress_scenarios" in p:
        result["stress_tests"] = stress(p["stress_scenarios"], positions, cash, base)
        warnings.append(
            "Stress scenarios are deterministic what-if calculations, not forecasts; symbol shocks override sector shocks, then market shock, and FX shocks compound separately."
        )
    return result


def fraction_to_json_number(value, rounding=None):
    value = fraction_value(value)
    if value.denominator == 1:
        return value.numerator
    places = fraction_decimal_places(value)
    if places is not None:
        scaled = value.numerator * (10**places // value.denominator)
        digits = int_to_decimal(abs(scaled)).rjust(places + 1, "0")
        sign = "-" if scaled < 0 else ""
        return JsonExactNumber(f"{sign}{digits[:-places]}.{digits[-places:]}" if places else f"{sign}{digits}")
    numerator_text = int_to_decimal(value.numerator)
    denominator_text = int_to_decimal(value.denominator)
    with localcontext() as ctx:
        ctx.prec = 50
        ctx.Emax = max(ctx.Emax, len(numerator_text) + len(denominator_text) + 10)
        ctx.Emin = min(ctx.Emin, -ctx.Emax)
        if rounding is not None:
            ctx.rounding = rounding
        raw = format(Decimal(numerator_text) / Decimal(denominator_text), "e")
    return JsonExactNumber(raw)


def lot_parts(value, lot, divisor=1):
    """Return the exact-ratio ideal quantity and its lot-floor without binary boundary drift."""
    exact = fraction_value(value) / fraction_value(divisor)
    return exact, int(exact / lot) * lot


def rebalance(p):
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
        symbol = text(row["symbol"], "symbol")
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
        symbol = text(row["symbol"], "symbol")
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


def metric_map(company):
    result = {}
    for metric in rows(company["metrics"], "metrics", 0):
        name = text(metric["name"], "metric name")
        if name in result:
            raise ValueError("duplicate metric name")
        value = metric.get("value")
        if value is not None:
            number(value, "metric value")
        result[name] = {
            "value": value,
            "unit": text(metric["unit"], "unit"),
            "basis": text(metric["basis"], "basis"),
            "period": text(company["period"], "period"),
            "source": metric.get("source"),
        }
    return result


def listing_premium(data):
    from bisect import bisect_right
    from datetime import datetime, timedelta, timezone
    from statistics import median

    def series(name, field):
        values = {}
        for row in rows(data[name], name, maximum=5000):
            raw = text(row["at"], "at")
            at = datetime.fromisoformat(raw.removesuffix("Z") + ("+00:00" if raw.endswith("Z") else ""))
            if at.tzinfo is None or "T" not in raw:
                raise ValueError("timestamp needs an explicit offset")
            at = at.astimezone(timezone.utc)
            if at in values:
                raise ValueError("duplicate timestamp")
            values[at] = positive(row[field], field)
            if name == "prices":
                values[at] = (values[at], positive(row["ratio"], "ratio"))
        return values

    meta = {key: text(data[key], key) for key in ("symbol", "reference", "currency", "reference_currency", "source")}
    if meta["symbol"].upper() == meta["reference"].upper():
        raise ValueError("distinct listings required")
    age = timedelta(hours=number(data["max_age_hours"], "max_age_hours", 0, 168))
    prices = series("prices", "price")
    refs = series("reference_prices", "price")
    fx = series("fx", "rate")
    if meta["currency"].upper() == meta["reference_currency"].upper() and any(rate != 1 for rate in fx.values()):
        raise ValueError("same currency requires unit FX")
    ref_times, fx_times = sorted(refs), sorted(fx)
    history, excluded = [], []
    for at, (price, ratio) in sorted(prices.items()):
        i, j = bisect_right(ref_times, at) - 1, bisect_right(fx_times, at) - 1
        if i < 0 or j < 0 or at - ref_times[i] > age or at - fx_times[j] > age:
            excluded.append(at.isoformat())
            continue
        ref, rate = refs[ref_times[i]], fx[fx_times[j]]
        # Round only the final ratio so equal premiums remain tied in the distribution.
        converted = fraction_value(ref) * fraction_value(rate) * fraction_value(ratio)
        fair = positive(float(converted), "converted")
        history.append(
            dict(
                at=at.isoformat(),
                price=price,
                ratio=ratio,
                reference_at=ref_times[i].isoformat(),
                reference_price=ref,
                fx_at=fx_times[j].isoformat(),
                fx=rate,
                converted=fair,
                premium=number(float(fraction_value(price) / converted - 1), "premium"),
            )
        )
    samples = [row["premium"] for row in history]
    current = samples[-1] if history and history[-1]["at"] == max(prices).isoformat() else None
    return {
        **meta,
        "history": history,
        "excluded": excluded,
        "max_age_hours": data["max_age_hours"],
        "current": current,
        "samples": len(samples),
        "median": float(median([fraction_value(x) for x in samples])) if samples else None,
        "minimum": min(samples, default=None),
        "maximum": max(samples, default=None),
        "percentile": 100 * sum(x <= current for x in samples) / len(samples) if current is not None else None,
        "basis": "Raw listing price / (reference price x FX x shares per listing unit) - 1. UTC. Missing or stale inputs excluded. Percentile includes ties.",
    }


def peers(p):
    extra = {}
    if "listing_premium" in p:
        extra["listing_premium"] = listing_premium(p["listing_premium"])
        if len(p) == 1:
            return extra
    companies = {}
    for row in rows(p["companies"], "companies", 2, 30):
        symbol = text(row["symbol"], "symbol")
        if symbol in companies:
            raise ValueError("duplicate company")
        companies[symbol] = metric_map(row)
    metrics = {}
    names = sorted({name for company in companies.values() for name in company})
    for name in names:
        values = {
            symbol: company[name]
            for symbol, company in companies.items()
            if name in company and company[name]["value"] is not None
        }
        bases = {(v["unit"], v["basis"], v["period"]) for v in values.values()}
        comparable = len(values) >= 2 and len(bases) == 1
        metrics[name] = {
            "values": values,
            "missing": [symbol for symbol in companies if symbol not in values],
            "comparable": comparable,
            "ascending": sorted(values, key=lambda symbol: values[symbol]["value"]) if comparable else None,
            "warning": None if comparable else "Need two values with identical unit, basis and period",
        }
    return {
        **extra,
        "metrics": metrics,
        "warnings": [
            "Ascending order is not an investment ranking. Currency amounts require explicit currency in unit; no automatic currency or accounting conversion."
        ],
    }


def financial_quality(before, after, industry=None):
    from _research_valuation_quality import build_industry_applicability, compute_extended_quality_metrics

    extended = compute_extended_quality_metrics(before, after)
    out = {
        **extended,
        "limitations": [
            "Null means missing, incompatible or undefined. Verify consecutive periods. Cash coverage excludes other payments and inflows. These indicators cannot establish fraud or solvency."
        ],
    }
    if industry is not None:
        out["applicability"] = build_industry_applicability(industry, text)
    return out


def supply_chain(data):
    revenue = positive(data["revenue"], "revenue")
    cost = positive(data["cost"], "cost")
    links = []
    for row in rows(data["links"], "links"):
        direction = row["direction"]
        if direction not in ("upstream", "downstream"):
            raise ValueError("invalid relationship")
        upstream = direction == "upstream"
        basis = cost if upstream else revenue
        amount = number(row["amount"], "amount", 0, basis)
        link = {key: text(row[key], key) for key in ("party", "source", "evidence")}
        link.update(
            direction=direction, amount=amount, exposure=amount / basis, basis="cost" if upstream else "revenue"
        )
        if "shock" in row or "pass_through" in row:
            if not upstream:
                raise ValueError("cost shocks require an upstream link")
            shock = number(row["shock"], "shock", -1)
            rate = number(row["pass_through"], "pass_through", 0, 1)
            delta = number(amount * shock, "cost_change")
            link.update(
                shock=shock,
                pass_through=rate,
                cost_change=delta,
                price_recovery=delta * rate,
                gross_profit_change=delta * rate - delta,
            )
        links.append(link)
    return {
        **{key: text(data[key], key) for key in ("symbol", "period", "currency")},
        "revenue": revenue,
        "cost": cost,
        "links": links,
        "basis": "Independent scenarios at fixed volume. Links may overlap. Evidence supplied by caller.",
    }


def disclosure(p):
    extra = {}
    if "supply_chain" in p:
        extra["supply_chain"] = supply_chain(p["supply_chain"])
    if "shareholder_return" in p:
        from _research_cashflows import shareholder_return

        extra["shareholder_return"] = shareholder_return(p["shareholder_return"], number, positive, text)
    if "liquidity" in p:
        from _research_cashflows import liquidity

        extra["liquidity"] = liquidity(p["liquidity"], number, integer, text, rows, iso_day)
    if extra and p.keys() == extra.keys():
        return extra
    return {**compare_disclosures(p), **extra}


def compare_disclosures(p):
    current, previous = p["current"], p["previous"]
    for document in (current, previous):
        text(document["source"], "source")
        body = text(document["text"], "text")
        if len(body) > 200000:
            raise ValueError("document exceeds 200000 characters")
    old, new = previous["text"].splitlines(), current["text"].splitlines()
    changes = []
    limit = integer(p.get("max_changes", 30), "max_changes", 1, 100)
    for tag, i, j, a, b in SequenceMatcher(None, old, new).get_opcodes():
        if tag == "equal":
            continue
        item = {"type": tag}
        for key, document, lines, start, end in (("previous", previous, old, i, j), ("current", current, new, a, b)):
            excerpt = "\n".join(lines[start:end])
            item[key] = {
                "source": document["source"],
                "lines": [start + 1, end] if end > start else None,
                "text": excerpt[:2000],
                "truncated": len(excerpt) > 2000,
            }
        changes.append(item)
    before, after = metric_map(previous), metric_map(current)
    metric_changes = {}
    for name in sorted(before.keys() | after.keys()):
        x, y = before.get(name), after.get(name)
        comparable = bool(
            x
            and y
            and x["value"] is not None
            and y["value"] is not None
            and x["unit"] == y["unit"]
            and x["basis"] == y["basis"]
        )
        metric_changes[name] = {
            "previous": x,
            "current": y,
            "comparable": comparable,
            "delta": y["value"] - x["value"] if comparable else None,
            "growth_pct": (y["value"] / x["value"] - 1) * 100 if comparable and x["value"] > 0 else None,
        }
    quality = p.get("financial_quality", False)
    if not isinstance(quality, bool):
        raise ValueError("financial_quality must be boolean")
    if quality and text(previous["period"], "period") == text(current["period"], "period"):
        raise ValueError("financial quality requires distinct periods")
    industry = p.get("industry")
    multi_period_result = None
    if p.get("periods") is not None:
        from _research_valuation_quality import evaluate_multi_period_anomalies

        multi_period_result = evaluate_multi_period_anomalies(p["periods"], metric_map, text, industry=industry)
    fq_payload = financial_quality(before, after, industry=industry) if quality else None
    if fq_payload is not None and multi_period_result is not None:
        fq_payload["multi_period"] = multi_period_result
    return {
        **({"financial_quality": fq_payload} if fq_payload is not None else {}),
        **(
            {"multi_period_anomalies": multi_period_result}
            if fq_payload is None and multi_period_result is not None
            else {}
        ),
        "text_changes": changes[:limit],
        "total_changes": len(changes),
        "truncated": len(changes) > limit,
        "metric_changes": metric_changes,
        "warnings": [
            "Text changes are evidence, not economic conclusions. Inputs must be verified full text; OCR and PDF extraction are performed by the host. Metric comparability relies on caller-provided accounting basis and units; nonpositive prior values have no ordinary growth rate."
        ],
    }


def snapshot(p):
    if not isinstance(p["previous"], dict) or not isinstance(p["current"], dict):
        raise ValueError("snapshots must be objects")
    changes = []
    missing = object()

    def unavailable(value):
        return value is None or isinstance(value, dict) and "error" in value

    def compare(old, new, path):
        if old is missing:
            status = "added"
        elif new is missing:
            status = "removed"
        elif unavailable(new) and not unavailable(old):
            status = "unavailable"
        elif unavailable(old) and not unavailable(new):
            status = "recovered"
        elif isinstance(old, dict) and isinstance(new, dict):
            for key in sorted(old.keys() | new.keys()):
                escaped = key.replace("~", "~0").replace("/", "~1")
                compare(old.get(key, missing), new.get(key, missing), f"{path}/{escaped}")
            return
        elif type(old) is type(new) and old == new:
            return
        else:
            status = "changed"
        changes.append(
            {
                "path": path,
                "status": status,
                "previous": None if old is missing else old,
                "current": None if new is missing else new,
            }
        )

    compare(p["previous"], p["current"], "")
    rules = p.get("rules")
    if rules is not None and not isinstance(rules, list):
        raise ValueError("rules must be a list of rule objects")
    from _snapshot_digest import build_snapshot_digest

    digest_bundle = build_snapshot_digest(p["previous"], p["current"], changes, rules=rules)
    return {
        "changes": changes,
        "prioritized_changes": digest_bundle["prioritized_changes"],
        "digest": digest_bundle["digest"],
        "data_quality": digest_bundle["data_quality"],
        "warnings": [
            "Lists are compared as whole values; align symbols and normalize units/timestamps before comparing. Removed keys describe input structure, not confirmed business events."
        ],
    }


def fetch_dataset(symbol, p):
    from backtest import fetch_kline

    symbol = text(symbol, "symbol")
    start = date.fromisoformat(p["start_date"]).isoformat()
    end = date.fromisoformat(p["end_date"]).isoformat()
    if start != p["start_date"] or end != p["end_date"] or start >= end:
        raise ValueError("start_date/end_date must be ordered YYYY-MM-DD")
    frame = fetch_kline(symbol, start, end)
    if frame.empty:
        raise ValueError("No price data in requested range")
    frame["date"] = frame["date"].dt.strftime("%Y-%m-%d")
    bars = frame.to_dict("records")
    basis = sorted({bar["adjusted"] for bar in bars if isinstance(bar.get("adjusted"), str) and bar["adjusted"]})
    return {
        "symbol": symbol,
        "bars": bars,
        "price_basis": ",".join(basis) if basis else "unspecified_provider_basis",
        "coverage": {
            "requested_start": start,
            "requested_end": end,
            "actual_start": bars[0]["date"],
            "actual_end": bars[-1]["date"],
        },
    }


def event_study(p):
    coverage = None
    if "symbol" in p or "benchmark" in p:
        from stock_data import detect_market

        if "prices" in p or "benchmark_prices" in p:
            raise ValueError("choose symbols or explicit prices, not both")
        if detect_market(p["symbol"]) != detect_market(p["benchmark"]):
            raise ValueError("stock and benchmark must belong to the same market")
        loaded = fetch_dataset(p["symbol"], p)
        benchmark = fetch_dataset(p["benchmark"], p)
        coverage = {"stock": loaded["coverage"], "benchmark": benchmark["coverage"]}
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
            "Event day is the first supplied stock trading date on/after the date (after_close shifts to the next trading session). Baseline is its prior close; negative horizons measure pre-event drift ending on the prior close. Verify complete, consistently adjusted same-market series; missing rows are not detected as holidays. Excess return is stock minus benchmark buy-and-hold return, not causal attribution. Overlapping events are not independent samples."
        ],
    }
    if has_details or any(h < 0 for h in horizons):
        result["pead_summary"] = build_pead_summary(events, horizons)
    return result


def robustness(p):
    import pandas as pd
    from _backtest_robustness import (
        DEFAULT_COST_MULTIPLIERS,
        classify_reference_regimes,
        compute_benchmark_attribution,
        compute_bias_checks,
        compute_cost_sensitivity,
        compute_regime_breakdown,
        compute_yearly_breakdown,
    )
    from _data_quality import build_data_quality, summarize_data_quality
    from backtest import CONDITION_OPERATORS, _resolve_refs, compute_metrics, get_indicator, simulate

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
    benchmark_price_basis = None
    if "benchmark" in p and p["benchmark"] is not None:
        if "benchmark_bars" in p and p["benchmark_bars"] is not None:
            raise ValueError("choose benchmark or benchmark_bars, not both")
        benchmark_symbol = text(p["benchmark"], "benchmark")
        if "symbols" not in p:
            raise ValueError("benchmark symbol requires symbols/start_date/end_date mode; use benchmark_bars offline")
        bench_ds = fetch_dataset(benchmark_symbol, p)
        benchmark_bars = bench_ds["bars"]
        benchmark_price_basis = bench_ds.get("price_basis")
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
    for ds_res, ds_in in zip(results, datasets):
        last_date = ds_in["bars"][-1]["date"] if ds_in.get("bars") else None
        warn_details = [c["detail"] for c in ds_res["bias_checks"] if c["status"] == "warn"]
        missing = ["benchmark"] if not benchmark_bars else []
        comp = [f"{ds_res['symbol']} price_basis={ds_res['price_basis']}"]
        if benchmark_symbol and benchmark_price_basis:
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
            "Each fold starts in cash with independently initialized indicators; windows are not a continuous portfolio. Training selects only supplied candidates; full-window sensitivity is in-sample, not validation. Per-symbol selection is independent; no automatic universe selection. Supplied adjusted OHLC, costs, corporate actions and historical price-limit limitations of run_backtest still apply. Missing trading dates and survivorship bias cannot be verified from input alone."
        ],
    }


def research_symbol(value):
    return _canonical_symbol(text(value, "symbol"))


def keyed(items, key):
    result = {}
    for item in rows(items, key, maximum=20000):
        name = research_symbol(item[key]) if key == "symbol" else text(item[key], key)
        if name in result:
            raise ValueError("duplicate key")
        result[name] = item
    return result


def weights(items, key, *, partial=False):
    values = {k: number(v[key], key, 0, 1) for k, v in items.items()}
    total = math.fsum(values.values())
    if total > 1 + 1e-9 or (not partial and abs(total - 1) > 1e-9):
        raise ValueError("invalid weight sum")
    return values


def attribution(p):
    extra = {}
    if "dividend_income" in p:
        from _research_cashflows import dividend_income

        extra["dividend_income"] = dividend_income(p["dividend_income"], number, positive, integer, text, rows, iso_day)
    if "decision_review" in p:
        from _decision_review import decision_review

        extra["decision_review"] = decision_review(p["decision_review"], prices, positive, number, integer, text)
    if extra and p.keys() == extra.keys():
        return extra
    return {**sector_attribution(p), **extra}


def sector_attribution(p):
    sectors = keyed(p["sectors"], "sector")
    portfolio_weights = weights(sectors, "weight")
    benchmark_weights = weights(sectors, "benchmark_weight")
    benchmark = {k: number(v["benchmark_return"], "benchmark_return", -1) for k, v in sectors.items()}
    market = math.fsum(benchmark_weights[k] * benchmark[k] for k in sectors)
    parts = []
    for k, v in sectors.items():
        w = portfolio_weights[k]
        local = number(v["return_local"], "return_local", -1)
        fx = number(v.get("fx_return", 0), "fx_return", -1)
        parts.append(
            {
                "sector": k,
                "allocation": (w - benchmark_weights[k]) * (benchmark[k] - market),
                "selection": w * (local - benchmark[k]),
                "fx": w * (1 + local) * fx,
            }
        )
    totals = {key: math.fsum(row[key] for row in parts) for key in ("allocation", "selection", "fx")}
    cost = number(p.get("cost_return", 0), "cost_return", 0)
    modeled = market + sum(totals.values()) - cost
    residual = number(p["actual_return"], "actual_return") - modeled if "actual_return" in p else None
    return {
        "market": market,
        **totals,
        "costs": -cost,
        "modeled_return": modeled,
        "residual": residual,
        "sectors": parts,
        "method": "Single period, beginning weights. Selection includes interaction. FX on portfolio only.",
    }


def iso_day(value):
    if date.fromisoformat(value).isoformat() != value:
        raise ValueError("expected YYYY-MM-DD")
    return value


def lookthrough(p):
    positions = keyed(p["positions"], "symbol")
    sources = {}
    funds = []
    for symbol, w in weights(positions, "weight").items():
        position = positions[symbol]
        if "holdings" in position:
            held = position["holdings"]
            children = weights(keyed(held, "symbol"), "weight", partial=True) if held != [] else {}
            if symbol in children:
                raise ValueError("self holding")
            funds.append(
                {
                    "symbol": symbol,
                    "as_of": iso_day(position["as_of"]),
                    "undisclosed_weight": w * max(0, 1 - math.fsum(children.values())),
                }
            )
        else:
            if "as_of" in position:
                raise ValueError("missing fund holdings")
            children = {symbol: 1}
        for child, share in children.items():
            if w * share:
                sources.setdefault(child, {})[symbol] = w * share
    exposures = [
        {"symbol": s, "weight": math.fsum(parts.values()), "sources": parts, "overlap": len(parts) > 1}
        for s, parts in sources.items()
    ]
    return {
        "exposures": sorted(exposures, key=lambda r: -r["weight"]),
        "funds": funds,
        "undisclosed_weight": math.fsum(f["undisclosed_weight"] for f in funds),
        "limitations": ["One level only. Disclosed holdings may be partial or from different reporting dates."],
    }


def earnings_surprise(a, b, symbol):
    if a["kind"] != "consensus" or b["kind"] != "actual":
        raise ValueError("expected consensus then actual")
    keys = ["period", "currency", "basis"]
    if "revenue" in a or "revenue" in b:
        keys.append("revenue_unit")
    if any(text(a[k], k) != text(b[k], k) for k in keys):
        raise ValueError("incompatible snapshots")
    result = {
        **{k: a[k] for k in keys},
        "symbol": symbol,
        "consensus_date": a["date"],
        "release_date": b["date"],
        "consensus_source": text(a["source"], "source"),
        "actual_source": text(b["source"], "source"),
    }
    for key in ("eps", "revenue"):
        if key not in a and key not in b:
            continue
        estimate, actual = number(a[key], key), number(b[key], key)
        delta = actual - estimate
        result[key] = {
            "estimate": estimate,
            "actual": actual,
            "delta": delta,
            "surprise_pct": delta / abs(estimate) * 100 if estimate else None,
            "direction": "above" if delta > 0 else "below" if delta < 0 else "inline",
        }
    if "eps" not in result and "revenue" not in result:
        raise ValueError("supply EPS or revenue")
    return result


def revisions(p):
    period = text(p["period"], "period")
    currency = text(p["currency"], "currency")
    a, b = p["previous"], p["current"]
    for item in (a, b):
        if item.get("period", period) != period or item.get("currency", currency) != currency:
            raise ValueError("inconsistent estimates")
    if iso_day(a["date"]) >= iso_day(b["date"]):
        raise ValueError("estimates out of order")
    symbols = [research_symbol(item["symbol"]) for item in (a, b) if "symbol" in item]
    if len(set(symbols)) > 1:
        raise ValueError("different issuers")
    if p.get("mode") == "surprise":
        if len(symbols) != 2:
            raise ValueError("both snapshots require a symbol")
        return earnings_surprise(a, b, symbols[0])
    if p.get("mode", "revision") != "revision":
        raise ValueError("unknown mode")
    old, new = number(a["eps"], "eps"), number(b["eps"], "eps")
    return price_bridge(old, new, a, b, period, currency)


def price_bridge(old, new, a, b, period, currency):
    ratio = positive(b["price"], "price") / positive(a["price"], "price")
    comparable = min(old, new) > 0
    return {
        "period": period,
        "currency": currency,
        "previous_date": a["date"],
        "current_date": b["date"],
        "eps_delta": new - old,
        "eps_change": new / old - 1 if old > 0 else None,
        "price_return": ratio - 1,
        "multiple_change": ratio * old / new - 1 if comparable else None,
        "eps_contribution": new / old - 1 if comparable else None,
        "multiple_contribution": ratio - new / old if comparable else None,
        "limitations": [
            "Reprice EPS first, then P/E. Nonpositive EPS prevents decomposition. Check analyst universe and split basis."
        ],
    }


def capacity(p):
    capital = fraction_value(positive(p["capital"], "capital"))
    participation = fraction_value(positive(p["participation"], "participation"))
    days = integer(p.get("days", 1), "days", 1)
    if participation > 1:
        raise ValueError("invalid participation")
    trades = []
    for symbol, t in keyed(p["trades"], "symbol").items():
        delta = abs(fraction_value(number(t["delta_weight"], "delta_weight", -1, 1)))
        values = t["turnover"]
        if not delta or not isinstance(values, list) or not values:
            raise ValueError("missing trade or turnover")
        adv = sum(fraction_value(number(v, "turnover", 0)) for v in values) / len(values)
        daily = adv * participation
        amount = delta * capital
        trades.append(
            {
                "symbol": symbol,
                "average_turnover": float(adv),
                "observations": len(values),
                "amount": float(amount),
                "days_required": math.ceil(amount / daily) if daily else None,
                "max_capital": float(daily * days / delta),
                "feasible": amount <= daily * days,
            }
        )
    limit = min(t["max_capital"] for t in trades)
    return {
        "max_capital": limit,
        "bottlenecks": [t["symbol"] for t in trades if t["max_capital"] == limit],
        "feasible": all(t["feasible"] for t in trades),
        "trades": trades,
        "limitations": [
            "Assumes constant average daily traded value. No price impact, trading restrictions or execution guarantee."
        ],
    }


def research_prices(bars, basis):
    history = prices(bars)
    if any("adjusted" in bar and bar["adjusted"] != basis for bar in bars):
        raise ValueError("inconsistent adjustment")
    return history


def research_market(symbol):
    if symbol.startswith("^"):
        from stock_data import _REGION_INDEX_SYMBOLS

        for region, indices in _REGION_INDEX_SYMBOLS.items():
            if symbol in indices:
                return region.upper()
        raise ValueError("unknown index market")
    return detect_market(symbol)


def similarity(p):
    if "symbol" in p:
        if "prices" in p:
            raise ValueError("conflicting price sources")
        data = fetch_dataset(p["symbol"], p)
        basis = data["price_basis"]
        history = research_prices(data["bars"], basis)
    else:
        if "start_date" in p or "end_date" in p:
            raise ValueError("offline prices define the date range")
        basis = text(p["price_basis"], "price_basis")
        history = research_prices(p["prices"], basis)
    dates = list(history)
    closes = list(history.values())
    window = integer(p["window"], "window", 1)
    horizon = integer(p["horizon"], "horizon", 1)
    top = integer(p.get("top", 5), "top", 1)
    query = len(dates) - 1 - window
    if query <= window + horizon:
        raise ValueError("no complete historical windows")
    returns = [price_return(a, b) for a, b in zip(closes, closes[1:])]
    target = returns[query:]
    candidates = []
    for i in range(window, query - horizon):
        distance = math.dist(returns[i - window : i], target) / math.sqrt(window)
        candidates.append((distance, i))
    matches = []
    occupied = set()
    for distance, i in sorted(candidates):
        span = range(i - window, i + horizon + 1)
        if occupied.isdisjoint(span):
            occupied.update(span)
            matches.append(
                {
                    "start": dates[i - window],
                    "end": dates[i],
                    "distance": distance,
                    "outcome_date": dates[i + horizon],
                    "forward_return": price_return(closes[i], closes[i + horizon]),
                }
            )
            if len(matches) == top:
                break
    return {
        "query_start": dates[query],
        "query_end": dates[-1],
        "price_basis": basis,
        "matches": matches,
        "mean_forward_return": math.fsum(m["forward_return"] for m in matches) / len(matches),
        "limitations": [
            "RMS daily return distance on supplied bars only. Historical matches are not independent forecasts."
        ],
    }


def ranks(values):
    from collections import Counter

    scores = {}
    offset = 0
    for value, n in sorted(Counter(values).items()):
        scores[value] = offset + (n - 1) / 2
        offset += n
    return [scores[x] for x in values]


def price_return(start, end):
    return float(fraction_value(end) / fraction_value(start) - 1)


class UnsupportedSecMetric(ValueError):
    """Only the static SEC metric catalog may be exposed in CLI diagnostics."""


def factor(p):
    from statistics import correlation, fmean, pstdev

    from _research_factors import (
        ALL_FACTORS,
        FUNDAMENTAL_FACTORS,
        FUNDAMENTAL_METRIC_CANDIDATES,
        build_subperiod_comparison,
        fundamental_scores,
        latest_pit_record,
        neutralize_cross_section,
        parse_fundamental_panels,
    )

    kind = p["factor"]
    if kind not in ALL_FACTORS:
        raise ValueError("unsupported factor")
    is_fundamental = kind in FUNDAMENTAL_FACTORS
    if is_fundamental:
        raw_lb = 0 if p.get("lookback") is None else p["lookback"]
        lookback = integer(raw_lb, "lookback", 0)
    else:
        lookback = integer(p["lookback"], "lookback", 2 if kind == "volatility" else 1)
    horizon = integer(p["horizon"], "horizon", 1)
    groups = integer(p["groups"], "groups", 2)

    neutralize_by = p.get("neutralize_by") or []
    if not isinstance(neutralize_by, list) or any(item not in ("sector", "market_cap") for item in neutralize_by):
        raise ValueError("neutralize_by must be a list of 'sector' and/or 'market_cap'")
    neutralize_by = list(dict.fromkeys(neutralize_by))

    explicit_metric = text(p["metric"], "metric") if p.get("metric") is not None else None
    direction = p.get("direction")
    if direction is not None and (isinstance(direction, bool) or direction not in (1, -1)):
        raise ValueError("direction must be 1 or -1")

    subperiods = p.get("subperiods")
    subperiod_mode = p.get("subperiod_mode")
    if subperiods is not None and subperiod_mode is not None:
        raise ValueError("choose subperiods or subperiod_mode, not both")
    if subperiod_mode is not None and subperiod_mode != "yearly":
        raise ValueError("subperiod_mode must be 'yearly'")
    if subperiods is not None:
        if not isinstance(subperiods, list) or not subperiods:
            raise ValueError("subperiods must be a non-empty array")
        for sp in subperiods:
            if not isinstance(sp, dict):
                raise ValueError("subperiods items must be objects")
            text(sp.get("label"), "subperiods.label")
            s_d = sp.get("start_date")
            e_d = sp.get("end_date")
            if (
                not isinstance(s_d, str)
                or not isinstance(e_d, str)
                or date.fromisoformat(s_d).isoformat() != s_d
                or date.fromisoformat(e_d).isoformat() != e_d
                or s_d > e_d
            ):
                raise ValueError("subperiods start_date/end_date must be ordered YYYY-MM-DD")

    if "symbols" in p:
        if "datasets" in p or not isinstance(p["symbols"], list):
            raise ValueError("conflicting sources")
        datasets = [{"symbol": s} for s in p["symbols"]]
    else:
        if "start_date" in p or "end_date" in p:
            raise ValueError("offline bars define the date range")
        datasets = p["datasets"]
    universe = keyed(datasets, "symbol")
    if len(universe) < groups or len({research_market(s) for s in universe}) != 1:
        raise ValueError("invalid universe")
    market = research_market(next(iter(universe)))
    panels = None
    pit_source = None
    if p.get("fundamental_panels") is not None:
        panels = parse_fundamental_panels(p["fundamental_panels"], set(universe), text, number, research_symbol)
        pit_source = "caller_pit_panels"
    elif is_fundamental:
        if "symbols" in p and market == "US":
            if neutralize_by:
                raise ValueError("neutralize_by requires fundamental_panels containing sector and/or market_cap")
            from sec_edgar import SEC_FACTOR_METRICS, pit_factor_records

            candidates = [explicit_metric] if explicit_metric else [m for m, _ in FUNDAMENTAL_METRIC_CANDIDATES[kind]]
            if SEC_FACTOR_METRICS.isdisjoint(candidates):
                raise UnsupportedSecMetric(
                    "This factor requires fundamental_panels or an explicit SEC metric: "
                    + ", ".join(sorted(SEC_FACTOR_METRICS))
                )
            pit_source = "sec_companyfacts_pit"
        else:
            raise ValueError(
                "fundamental factors require fundamental_panels with filed_date (or US symbols for SEC PIT data)"
            )
    elif neutralize_by:
        raise ValueError("neutralize_by requires fundamental_panels containing sector and/or market_cap")

    if "symbols" in p:
        universe = {s: fetch_dataset(s, p) for s in universe}
    bases = {text(d["price_basis"], "price_basis") for d in universe.values()}
    if len(bases) != 1:
        raise ValueError("incompatible universe")
    basis = bases.pop()
    histories = {s: research_prices(d["bars"], basis) for s, d in universe.items()}

    if pit_source == "sec_companyfacts_pit":
        panels = {s: pit_factor_records(s) for s in universe}

    dates = sorted(set().union(*histories.values()))
    periods = []
    metrics_used: set[str] = set()
    for i in range(lookback, len(dates) - horizon, horizon):
        day, end = dates[i], dates[i + horizon]
        raw_scores, forward, sectors, market_caps = [], [], [], []
        if is_fundamental:
            records = {
                sym: rec
                for sym, history in histories.items()
                if day in history and (rec := latest_pit_record(panels.get(sym, []), day)) is not None
            }
            used_metric, selected = fundamental_scores(records, kind, explicit_metric, direction)
            if used_metric:
                metrics_used.add(used_metric)
            for sym, score in selected.items():
                history = histories[sym]
                rec = records[sym]
                raw_scores.append(score)
                forward.append(price_return(history[day], history[end]) if end in history else None)
                sectors.append(rec.get("sector"))
                market_caps.append(rec.get("market_cap"))
        else:
            for sym, history in histories.items():
                try:
                    past = [history[d] for d in dates[i - lookback : i + 1]]
                except KeyError:
                    continue
                if kind == "volatility":
                    score = pstdev(price_return(a, b) for a, b in zip(past, past[1:]))
                else:
                    score = price_return(past[0], past[-1]) * (1 if kind == "momentum" else -1)
                if direction == -1:
                    score = -score
                raw_scores.append(score)
                forward.append(price_return(past[-1], history[end]) if end in history else None)
                if panels is not None:
                    rec = latest_pit_record(panels.get(sym, []), day)
                    sectors.append(rec.get("sector") if rec else None)
                    market_caps.append(rec.get("market_cap") if rec else None)
                else:
                    sectors.append(None)
                    market_caps.append(None)

        if neutralize_by and raw_scores:
            neutralized = neutralize_cross_section(raw_scores, sectors, market_caps, neutralize_by)
            paired = [(s, f) for s, f in zip(neutralized, forward) if s is not None]
            scores = [s for s, _ in paired]
            forward = [f for _, f in paired]
        else:
            scores = raw_scores

        n = len(scores)
        row = {
            "date": day,
            "end": end,
            "n": n,
            "missing_forward": forward.count(None),
            "ic": None,
            "rank_ic": None,
            "spread": None,
        }
        if is_fundamental:
            row["metric"] = used_metric
        periods.append(row)
        if n < groups:
            continue
        rank = ranks(scores)
        if None not in forward and len(set(scores)) > 1 and len(set(forward)) > 1:
            row["ic"] = correlation(scores, forward)
            row["rank_ic"] = correlation(rank, ranks(forward))
        buckets = [[] for _ in range(groups)]
        for r, value in zip(rank, forward):
            buckets[int(r * groups / n)].append(value)
        means = [fmean(b) if b and None not in b else None for b in buckets]
        row["group_returns"] = means
        if means[0] is not None and means[-1] is not None:
            row["spread"] = means[-1] - means[0]
    if not any(row["n"] >= groups for row in periods):
        raise ValueError("insufficient coverage")
    group_returns = zip(*(row["group_returns"] for row in periods if "group_returns" in row))
    summary = {"mean_group_returns": [], "group_samples": []}
    for group in group_returns:
        samples = [value for value in group if value is not None]
        summary["mean_group_returns"].append(fmean(samples) if samples else None)
        summary["group_samples"].append(len(samples))
    for key in ("ic", "rank_ic", "spread"):
        valid = [row[key] for row in periods if row[key] is not None]
        summary["mean_" + key] = fmean(valid) if valid else None
        summary[key + "_samples"] = len(valid)
    result = {
        "factor": kind,
        "price_basis": basis,
        "periods": periods,
        **summary,
        "coverage": {
            s: {"start": next(iter(h)), "end": next(reversed(h)), "bars": len(h)} for s, h in histories.items()
        },
        "limitations": [
            "Non-overlapping forward windows on union of dates. Missing future returns suppress affected groups and period correlations. Check price basis, survivorship and missing returns. Spreads exclude costs."
        ],
    }
    if is_fundamental:
        result["pit_source"] = pit_source
        result["metrics_used"] = sorted(metrics_used)
        result["limitations"].append(
            "Fundamental observations strictly require filed_date <= rebalance date; verify point-in-time provenance and accounting comparability."
        )
    if neutralize_by:
        result["neutralize_by"] = neutralize_by
    if subperiods is not None or subperiod_mode is not None:
        result["subperiod_comparison"] = build_subperiod_comparison(
            periods, groups, subperiods=subperiods, subperiod_mode=subperiod_mode
        )
    return result


def comparison(p):
    """Use identical observed dates for every line and every correlation cell."""
    from itertools import combinations

    from _research_events_risk import _safe_pearson

    raw = p["histories"]
    if not isinstance(raw, dict) or not 2 <= len(raw) <= 6:
        raise ValueError("select two to six histories")
    histories = {text(symbol, "symbol"): prices(points) for symbol, points in raw.items()}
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


def desktop(p):
    from _desktop_research import desktop as analyze

    return analyze(p)


RESEARCH_COMMANDS = {
    "desktop": desktop,
    "comparison": comparison,
    "factor": factor,
    "similarity": similarity,
    "capacity": capacity,
    "revisions": revisions,
    "lookthrough": lookthrough,
    "attribution": attribution,
}

COMMANDS = {
    **RESEARCH_COMMANDS,
    "position_size": position_size,
    "dcf": dcf,
    "portfolio": portfolio,
    "rebalance": rebalance,
    "peers": peers,
    "disclosure": disclosure,
    "snapshot": snapshot,
    "event_study": event_study,
    "robustness": robustness,
}


def main():
    utf8_stdio()
    parser = JsonArgumentParser(description=__doc__)
    parser.add_argument("command", choices=COMMANDS)
    parser.add_argument("--input", help="JSON file; otherwise read stdin")
    args = parser.parse_args()
    try:
        raw = Path(args.input).read_text(encoding="utf-8") if args.input else sys.stdin.read()

        def reject_constant(_value):
            raise ValueError("JSON numbers must be finite")

        payload = json.loads(
            raw,
            parse_constant=reject_constant,
            parse_float=RawNumber
            if args.command in {"rebalance", "portfolio"}
            else lambda value: number(float(value), "JSON number"),
            parse_int=RawNumber if args.command in {"rebalance", "portfolio"} else None,
        )
        if not isinstance(payload, dict):
            raise ValueError("input must be a JSON object")
        result = COMMANDS[args.command](payload)
        if args.command in RESEARCH_COMMANDS or args.command == "robustness":
            result = json_safe(result)
        output = (
            json_dumps_exact(result)
            if args.command in {"rebalance", "portfolio"}
            else json.dumps(result, ensure_ascii=False, allow_nan=False)
        )
        output.encode("utf-8")
    except UnsupportedSecMetric as exc:
        result = {"error": str(exc)}
        output = json.dumps(result)
    except (ValueError, TypeError, KeyError, IndexError, OverflowError, OSError):
        result = {
            "error": "Invalid input: check required fields, types, finite values, dates and documented constraints"
        }
        output = json.dumps(result)
    except Exception:
        result = {"error": "Analysis failed; check input and installed dependencies"}
        output = json.dumps(result)
    print(output)
    return 1 if "error" in result else 0


if __name__ == "__main__":
    sys.exit(main())
