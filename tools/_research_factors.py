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
    raw_panels: list[dict], universe_symbols: set[str], text_fn, number_fn, symbol_fn
) -> dict[str, list[dict]]:
    """Validate and sort point-in-time fundamental records per symbol by filed_date."""
    if not isinstance(raw_panels, list) or not raw_panels:
        raise ValueError("fundamental_panels must be a non-empty array")
    parsed: dict[str, list[dict]] = {}
    for entry in raw_panels:
        if not isinstance(entry, dict):
            raise ValueError("fundamental_panels items must be objects")
        sym = symbol_fn(entry.get("symbol"))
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
            if period_end is not None and period_end > filed:
                raise ValueError("fundamental record period_end must not exceed filed_date")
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
        if len({rec["period_end"] is None for rec in norm_recs}) > 1:
            raise ValueError("period_end must be present for every record of a symbol or omitted for all")
        norm_recs.sort(key=lambda item: (item["filed_date"], item["period_end"] or ""))
        parsed[sym] = norm_recs
    return parsed


def latest_pit_record(records: list[dict], as_of_day: str) -> dict | None:
    """Return latest fundamental record with filed_date <= as_of_day (strict point-in-time)."""
    best = None
    latest_period = ""
    for rec in records:
        if rec["filed_date"] > as_of_day:
            break
        period = rec.get("period_end") or rec["filed_date"]
        if period >= latest_period:
            latest_period = period
            best = rec
    return best


def fundamental_scores(records: dict[str, dict], kind: str, metric: str | None, direction: int | None):
    """Choose by current coverage only, breaking ties by declared candidate priority."""
    candidates = FUNDAMENTAL_METRIC_CANDIDATES[kind]
    if metric:
        candidates = [(metric, dict(candidates).get(metric, "pos"))]
    best_key, best_scores = None, {}
    for key, mode in candidates:
        scores = {}
        for symbol, record in records.items():
            value = record["metrics"].get(key)
            if value is None or (mode == "inv" and value <= 0):
                continue
            if mode == "inv":
                value = 1.0 / value
            elif mode == "neg":
                value = -value
            scores[symbol] = -value if direction == -1 else value
        if len(scores) > len(best_scores):
            best_key, best_scores = key, scores
    return best_key, best_scores


def neutralize_cross_section(
    scores: list[float],
    sectors: list[str | None],
    market_caps: list[float | None],
    neutralize_by: list[str],
) -> list[float | None]:
    """Cross-sectional neutralization by sector (demeaning, min 2 peers) and/or log(market_cap) (OLS residual, min 3)."""
    by_sector = "sector" in neutralize_by
    by_size = "market_cap" in neutralize_by
    if not by_sector and not by_size:
        return list(scores)
    groups: dict[str, list[int]] = {}
    sizes = [0.0] * len(scores)
    for i, (sector, cap) in enumerate(zip(sectors, market_caps)):
        if by_sector and sector is None:
            continue
        if by_size:
            if cap is None or cap <= 0:
                continue
            sizes[i] = math.log(cap)
        groups.setdefault(sector if by_sector else "", []).append(i)

    # Demean both variables on exactly the same complete peers before fitting size.
    out: list[float | None] = [None] * len(scores)
    valid = []
    residuals = list(scores)
    for peers in groups.values():
        if len(peers) < 2:
            continue
        mean_score = fmean(scores[i] for i in peers)
        mean_size = fmean(sizes[i] for i in peers)
        for i in peers:
            residuals[i] -= mean_score
            sizes[i] -= mean_size
        valid.extend(peers)
    if by_size and len(valid) < 3:
        return out
    sxx = math.fsum(sizes[i] ** 2 for i in valid)
    slope = math.fsum(sizes[i] * residuals[i] for i in valid) / sxx if sxx else 0.0
    noise = 8 * math.ulp(max((abs(scores[i]) for i in valid), default=0.0))
    for i in valid:
        fitted = slope * sizes[i]
        # Do not rank floating point noise when size fully explains the scores.
        out[i] = 0.0 if math.isclose(residuals[i], fitted, rel_tol=1e-12, abs_tol=noise) else residuals[i] - fitted
    return out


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
                [r for r in periods if sp["start_date"] <= r["date"] <= r["end"] <= sp["end_date"]],
            )
            for sp in subperiods
        ]
    elif subperiod_mode == "yearly":
        by_year: dict[str, list[dict]] = {}
        for row in periods:
            if row["date"][:4] == row["end"][:4]:
                by_year.setdefault(row["date"][:4], []).append(row)
        buckets = [(yr, rows[0]["date"], rows[-1]["end"], rows) for yr, rows in sorted(by_year.items())]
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
