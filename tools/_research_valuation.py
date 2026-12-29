"""Stateless research: valuation."""

import math
from decimal import Decimal

from _research_inputs import display_symbol, fraction_value, number, positive, research_symbol, rows, text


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
    if research_symbol(meta["symbol"]) == research_symbol(meta["reference"]):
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
    spellings = {}
    companies = {}
    for row in rows(p["companies"], "companies", 2, 30):
        symbol = display_symbol(row["symbol"], spellings)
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
