"""Deterministic analytics for R9 (point-in-time fundamental factors, neutralization, subperiods)."""

from __future__ import annotations

import math
from datetime import date
from statistics import fmean

PRICE_FACTORS = {"momentum", "reversal", "volatility"}
FUNDAMENTAL_FACTORS = {"value", "quality", "growth", "expectation", "return", "risk"}
ALL_FACTORS = PRICE_FACTORS | FUNDAMENTAL_FACTORS

FUNDAMENTAL_METRIC_CANDIDATES: dict[str, list[tuple[str, str]]] = {
    "value": [
        ("value_score", "pos"),
        ("earnings_yield", "pos"),
        ("fcf_yield", "pos"),
        ("book_to_market", "pos"),
        ("pe", "inv"),
        ("pb", "inv"),
    ],
    "quality": [
        ("quality_score", "pos"),
        ("roic", "pos"),
        ("roe", "pos"),
        ("gross_margin", "pos"),
        ("cash_conversion", "pos"),
    ],
    "growth": [
        ("growth_score", "pos"),
        ("revenue_growth", "pos"),
        ("eps_growth", "pos"),
        ("net_income_growth", "pos"),
    ],
    "expectation": [
        ("expectation_score", "pos"),
        ("eps_revision_pct", "pos"),
        ("earnings_surprise_pct", "pos"),
    ],
    "return": [
        ("return_score", "pos"),
        ("shareholder_yield", "pos"),
        ("dividend_yield", "pos"),
        ("buyback_yield", "pos"),
    ],
    "risk": [
        ("risk_score", "pos"),
        ("debt_to_equity", "neg"),
        ("beta", "neg"),
        ("leverage", "neg"),
        ("volatility", "neg"),
    ],
}


def parse_fundamental_panels(
    raw_panels: list[dict], universe_symbols: set[str], text_fn, number_fn
) -> dict[str, list[dict]]:
    """Validate and sort point-in-time fundamental records per symbol by filed_date."""
    if not isinstance(raw_panels, list) or not raw_panels:
        raise ValueError("fundamental_panels must be a non-empty array")
    parsed: dict[str, list[dict]] = {}
    for entry in raw_panels:
        if not isinstance(entry, dict):
            raise ValueError("fundamental_panels items must be objects")
        sym = text_fn(entry.get("symbol"), "fundamental_panels.symbol")
        if sym in parsed:
            raise ValueError(f"duplicate symbol in fundamental_panels: {sym}")
        if sym not in universe_symbols:
            raise ValueError(f"fundamental_panels symbol not in universe: {sym}")
        recs = entry.get("records")
        if not isinstance(recs, list) or not recs:
            raise ValueError(f"fundamental_panels({sym}).records must be a non-empty array")
        norm_recs = []
        for r in recs:
            if not isinstance(r, dict):
                raise ValueError("fundamental record must be an object")
            filed = r.get("filed_date")
            if not isinstance(filed, str) or date.fromisoformat(filed).isoformat() != filed:
                raise ValueError("fundamental record filed_date must be YYYY-MM-DD")
            period_end = r.get("period_end")
            if period_end is not None and (
                not isinstance(period_end, str) or date.fromisoformat(period_end).isoformat() != period_end
            ):
                raise ValueError("fundamental record period_end must be YYYY-MM-DD")
            metrics = r.get("metrics")
            if not isinstance(metrics, dict):
                raise ValueError("fundamental record metrics must be an object")
            clean_metrics = {
                text_fn(k, "metric"): number_fn(v, f"metrics.{k}") for k, v in metrics.items() if v is not None
            }
            mc = number_fn(r["market_cap"], "market_cap") if r.get("market_cap") is not None else None
            if mc is not None and mc <= 0:
                raise ValueError("market_cap must be positive")
            norm_recs.append(
                {
                    "filed_date": filed,
                    "period_end": period_end,
                    "sector": text_fn(r["sector"], "sector") if r.get("sector") is not None else None,
                    "market_cap": mc,
                    "metrics": clean_metrics,
                }
            )
        norm_recs.sort(key=lambda item: (item["filed_date"], item["period_end"] or ""))
        parsed[sym] = norm_recs
    return parsed


def latest_pit_record(records: list[dict], as_of_day: str) -> dict | None:
    """Return latest fundamental record with filed_date <= as_of_day (strict point-in-time)."""
    best = None
    for rec in records:
        if rec["filed_date"] <= as_of_day:
            best = rec
        else:
            break
    return best


def extract_fundamental_score(
    record: dict,
    factor_kind: str,
    explicit_metric: str | None = None,
    direction: int | None = None,
) -> tuple[float | None, str | None]:
    metrics = record.get("metrics", {})
    if explicit_metric is not None:
        if explicit_metric not in metrics:
            return None, None
        return metrics[explicit_metric] * (-1.0 if direction == -1 else 1.0), explicit_metric

    for key, mode in FUNDAMENTAL_METRIC_CANDIDATES[factor_kind]:
        if key not in metrics:
            continue
        val = metrics[key]
        if mode == "inv":
            if val <= 0:
                continue
            score = 1.0 / val
        elif mode == "neg":
            score = -val
        else:
            score = val
        return (-score if direction == -1 else score), key
    return None, None


def neutralize_cross_section(
    scores: list[float],
    sectors: list[str | None],
    market_caps: list[float | None],
    neutralize_by: list[str],
) -> list[float | None]:
    """Cross-sectional neutralization by sector (demeaning, min 2 peers) and/or log(market_cap) (OLS residual, min 3)."""
    vals: list[float | None] = list(scores)

    if "sector" in neutralize_by:
        groups: dict[str, list[int]] = {}
        for i, (v, sec) in enumerate(zip(vals, sectors)):
            if v is None or sec is None:
                vals[i] = None
                continue
            groups.setdefault(sec, []).append(i)
        for idxs in groups.values():
            if len(idxs) < 2:
                vals[idxs[0]] = None
                continue
            m = fmean(vals[i] for i in idxs)  # type: ignore[misc]
            for i in idxs:
                vals[i] = vals[i] - m  # type: ignore[operator]

    if "market_cap" in neutralize_by:
        valid_idxs = [
            i for i, (v, mc) in enumerate(zip(vals, market_caps)) if v is not None and mc is not None and mc > 0
        ]
        if len(valid_idxs) < 3:
            return [None] * len(vals)
        valid_set = set(valid_idxs)
        for i in range(len(vals)):
            if i not in valid_set:
                vals[i] = None
        xs = [math.log(market_caps[i]) for i in valid_idxs]  # type: ignore[arg-type]
        ys = [vals[i] for i in valid_idxs]  # type: ignore[misc]
        mx, my = fmean(xs), fmean(ys)
        sxx = sum((x - mx) ** 2 for x in xs)
        if sxx > 0:
            slope = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / sxx
            intercept = my - slope * mx
            for idx, x, y in zip(valid_idxs, xs, ys):
                vals[idx] = y - (intercept + slope * x)
        else:
            for idx, y in zip(valid_idxs, ys):
                vals[idx] = y - my
    return vals


def build_subperiod_comparison(
    periods: list[dict],
    groups: int,
    subperiods: list[dict] | None = None,
    subperiod_mode: str | None = None,
) -> list[dict]:
    """Compare factor IC, RankIC, spread, and group returns across explicit or yearly subperiods."""
    if subperiods is not None:
        buckets = [
            (
                sp["label"],
                sp["start_date"],
                sp["end_date"],
                [r for r in periods if sp["start_date"] <= r["date"] <= sp["end_date"]],
            )
            for sp in subperiods
        ]
    elif subperiod_mode == "yearly":
        by_year: dict[str, list[dict]] = {}
        for row in periods:
            by_year.setdefault(row["date"][:4], []).append(row)
        buckets = [(yr, rows[0]["date"], rows[-1]["date"], rows) for yr, rows in sorted(by_year.items())]
    else:
        return []

    out = []
    for label, s_date, e_date, matched in buckets:
        valid_groups = [row["group_returns"] for row in matched if "group_returns" in row]
        mean_group_returns = (
            [fmean(s) if (s := [v for v in grp if v is not None]) else None for grp in zip(*valid_groups)]
            if valid_groups
            else [None] * groups
        )
        ics = [row["ic"] for row in matched if row.get("ic") is not None]
        rics = [row["rank_ic"] for row in matched if row.get("rank_ic") is not None]
        spreads = [row["spread"] for row in matched if row.get("spread") is not None]
        out.append(
            {
                "label": label,
                "start_date": s_date,
                "end_date": e_date,
                "periods_count": len(matched),
                "ic_samples": len(ics),
                "mean_ic": fmean(ics) if ics else None,
                "rank_ic_samples": len(rics),
                "mean_rank_ic": fmean(rics) if rics else None,
                "spread_samples": len(spreads),
                "mean_spread": fmean(spreads) if spreads else None,
                "mean_group_returns": mean_group_returns,
            }
        )
    return out
