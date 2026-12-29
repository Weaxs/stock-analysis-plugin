"""Stateless research: factors."""

import math
from datetime import date

from _research_inputs import (
    fetch_dataset,
    fraction_value,
    integer,
    keyed,
    number,
    positive,
    prices,
    research_symbol,
    text,
)
from _stock_codes import detect_market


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
