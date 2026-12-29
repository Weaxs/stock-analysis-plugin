"""Stateless research: attribution."""

import math

from _research_inputs import integer, iso_day, keyed, number, positive, prices, research_symbol, rows, text, weights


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
