"""Deterministic analytics for R10 (PEAD event study) and R12 (portfolio risk contribution)."""

from __future__ import annotations

import math
from bisect import bisect_left, bisect_right
from datetime import date
from fractions import Fraction
from statistics import StatisticsError, correlation, fmean, median

VALID_RELEASE_SESSIONS = {"before_open", "after_close", "intraday"}
VALID_SURPRISE_BUCKETS = {"beat", "miss", "inline", "unknown"}


def _quantile(sorted_values: list[float], q: float) -> float | None:
    if not sorted_values:
        return None
    if len(sorted_values) == 1:
        return sorted_values[0]
    pos = (len(sorted_values) - 1) * q
    lo, hi = math.floor(pos), math.ceil(pos)
    if lo == hi:
        return sorted_values[lo]
    return sorted_values[lo] + (sorted_values[hi] - sorted_values[lo]) * (pos - lo)


# ---------------------------------------------------------------------------
# R10: PEAD / Event Study
# ---------------------------------------------------------------------------


def normalize_event_specs(p: dict, text_fn, number_fn) -> tuple[list[dict], bool]:
    """Normalize event_dates and/or event_details into ordered unique event specs."""
    has_dates = p.get("event_dates") is not None
    has_details = p.get("event_details") is not None
    if not has_dates and not has_details:
        raise ValueError("provide event_dates or event_details")

    by_date: dict[str, dict] = {}
    if has_dates:
        event_dates = p["event_dates"]
        if (
            not isinstance(event_dates, list)
            or not 1 <= len(event_dates) <= 100
            or len(set(event_dates)) != len(event_dates)
        ):
            raise ValueError("event_dates must be unique, 1..100 dates")
        for d in event_dates:
            if not isinstance(d, str) or date.fromisoformat(d).isoformat() != d:
                raise ValueError("event date must be YYYY-MM-DD")
            by_date[d] = {"event_date": d}

    if has_details:
        details = p["event_details"]
        if not isinstance(details, list) or not 1 <= len(details) <= 100:
            raise ValueError("event_details must contain 1..100 items")
        seen: set[str] = set()
        for row in details:
            if not isinstance(row, dict):
                raise ValueError("event_details items must be objects")
            d = row.get("date")
            if not isinstance(d, str) or date.fromisoformat(d).isoformat() != d:
                raise ValueError("event_details date must be YYYY-MM-DD")
            if d in seen:
                raise ValueError(f"duplicate event_details date: {d}")
            seen.add(d)
            if has_dates and d not in by_date:
                raise ValueError(f"event_details date {d} not in event_dates")
            spec = by_date.setdefault(d, {"event_date": d})
            if row.get("release_session") is not None:
                sess = text_fn(row["release_session"], "release_session")
                if sess not in VALID_RELEASE_SESSIONS:
                    raise ValueError(f"release_session must be one of {sorted(VALID_RELEASE_SESSIONS)}")
                spec["release_session"] = sess
            if row.get("surprise_bucket") is not None:
                bucket = text_fn(row["surprise_bucket"], "surprise_bucket")
                if bucket not in VALID_SURPRISE_BUCKETS:
                    raise ValueError(f"surprise_bucket must be one of {sorted(VALID_SURPRISE_BUCKETS)}")
                spec["surprise_bucket"] = bucket
            if row.get("surprise_pct") is not None:
                spec["surprise_pct"] = number_fn(row["surprise_pct"], "surprise_pct")
            if row.get("label") is not None:
                spec["label"] = text_fn(row["label"], "label")

    if not 1 <= len(by_date) <= 100:
        raise ValueError("events must contain 1..100 unique dates")
    return [by_date[d] for d in sorted(by_date)], has_details


def resolve_event_index(dates: list[str], event_date: str, release_session: str | None) -> int:
    """Map announcement date + release session to the first impacted trading session."""
    return bisect_right(dates, event_date) if release_session == "after_close" else bisect_left(dates, event_date)


def summarize_excess_values(values: list[float]) -> dict:
    if not values:
        return {
            "samples": 0,
            "mean_excess_return_pct": None,
            "median_excess_return_pct": None,
            "p25_excess_return_pct": None,
            "p75_excess_return_pct": None,
            "min_excess_return_pct": None,
            "max_excess_return_pct": None,
            "positive_fraction": None,
        }
    ordered = sorted(values)
    return {
        "samples": len(ordered),
        "mean_excess_return_pct": fmean(ordered),
        "median_excess_return_pct": median(ordered),
        "p25_excess_return_pct": _quantile(ordered, 0.25),
        "p75_excess_return_pct": _quantile(ordered, 0.75),
        "min_excess_return_pct": ordered[0],
        "max_excess_return_pct": ordered[-1],
        "positive_fraction": sum(v > 0 for v in ordered) / len(ordered),
    }


def build_pead_summary(events: list[dict], horizons: list[int]) -> dict:
    """Summarize pre-event drift, post-event drift, and surprise-bucket breakdown."""

    def _horizon_map(target_events: list[dict], hs: list[int]) -> dict:
        return {
            str(h): summarize_excess_values(
                [
                    w["excess_return_pct"]
                    for e in target_events
                    for w in e["windows"]
                    if w["horizon"] == h and w["excess_return_pct"] is not None
                ]
            )
            for h in hs
        }

    buckets: dict[str, list[dict]] = {}
    for e in events:
        b = e.get("surprise_bucket")
        if b is not None:
            buckets.setdefault(b, []).append(e)

    return {
        "pre_event_drift": _horizon_map(events, [h for h in horizons if h < 0]),
        "post_event_drift": _horizon_map(events, [h for h in horizons if h >= 0]),
        "by_surprise_bucket": {
            bucket: {"event_count": len(evts), "horizons": _horizon_map(evts, horizons)}
            for bucket, evts in sorted(buckets.items())
        },
    }


# ---------------------------------------------------------------------------
# R12: Portfolio Risk Contribution, Rolling & Downside Correlations, Style Exposure
# ---------------------------------------------------------------------------


def _safe_return(p0, p1) -> float | None:
    try:
        f0, f1 = float(p0), float(p1)
        if f0 > 0 and math.isfinite(f0) and math.isfinite(f1):
            r = f1 / f0 - 1.0
            if math.isfinite(r):
                return r
    except (OverflowError, ValueError, ZeroDivisionError):
        pass
    try:
        r = float(Fraction(p1) / Fraction(p0) - 1)
        return r if math.isfinite(r) else None
    except (OverflowError, ValueError, ZeroDivisionError):
        return None


def _pair_common_returns(
    hist_a: dict[str, float], hist_b: dict[str, float]
) -> tuple[list[tuple[str, str]], list[float], list[float]]:
    common_days = sorted(set(hist_a) & set(hist_b))
    if len(common_days) < 2:
        return [], [], []
    ret_dates, ra, rb = [], [], []
    for d0, d1 in zip(common_days, common_days[1:]):
        r_a = _safe_return(hist_a[d0], hist_a[d1])
        r_b = _safe_return(hist_b[d0], hist_b[d1])
        if r_a is not None and r_b is not None:
            ret_dates.append((d0, d1))
            ra.append(r_a)
            rb.append(r_b)
    return ret_dates, ra, rb


def _safe_pearson(x: list[float], y: list[float]) -> float | None:
    if len(x) < 3 or len(x) != len(y) or len(set(x)) <= 1 or len(set(y)) <= 1:
        return None
    try:
        val = correlation(x, y)
    except (StatisticsError, ValueError, OverflowError):
        return None
    return max(-1.0, min(1.0, float(val))) if math.isfinite(val) else None


def _rolling_pearson_series(
    ret_dates: list[str], ra: list[float], rb: list[float], window: int
) -> list[tuple[str, float]]:
    """Vectorized rolling Pearson via numpy sliding windows, with safe fallback."""
    n = len(ret_dates)
    if n < window or window < 3:
        return []
    import numpy as np

    xa = np.asarray(ra, dtype=np.float64)
    xb = np.asarray(rb, dtype=np.float64)
    # Use vectorized sliding_window_view when well-conditioned; falls back per-window on extreme magnitudes.
    max_abs = max(float(np.max(np.abs(xa))), float(np.max(np.abs(xb))))
    if 1e-12 < max_abs < 1e12:
        wa = np.lib.stride_tricks.sliding_window_view(xa, window)
        wb = np.lib.stride_tricks.sliding_window_view(xb, window)
        da = wa - wa.mean(axis=1, keepdims=True)
        db = wb - wb.mean(axis=1, keepdims=True)
        na = np.linalg.norm(da, axis=1)
        nb = np.linalg.norm(db, axis=1)
        varying = (np.ptp(wa, axis=1) > 0) & (np.ptp(wb, axis=1) > 0)
        denom = na * nb
        series = []
        for idx in range(len(denom)):
            if varying[idx] and denom[idx] > 0 and math.isfinite(float(denom[idx])):
                c = float(np.dot(da[idx], db[idx]) / denom[idx])
                if math.isfinite(c):
                    series.append((ret_dates[idx + window - 1], max(-1.0, min(1.0, c))))
        return series

    series = []
    for end in range(window, n + 1):
        c = _safe_pearson(ra[end - window : end], rb[end - window : end])
        if c is not None:
            series.append((ret_dates[end - 1], c))
    return series


def compute_rolling_correlations(histories: dict[str, dict[str, float]], window: int) -> list[dict]:
    symbols = list(histories)
    results = []
    for i, sym_a in enumerate(symbols):
        for sym_b in symbols[i + 1 :]:
            ret_dates, ra, rb = _pair_common_returns(histories[sym_a], histories[sym_b])
            series = _rolling_pearson_series([end for _, end in ret_dates], ra, rb, window)
            if series:
                vals = [c for _, c in series]
                min_d, min_v = min(series, key=lambda item: item[1])
                max_d, max_v = max(series, key=lambda item: item[1])
                results.append(
                    {
                        "symbols": [sym_a, sym_b],
                        "window": window,
                        "rolling_points": len(series),
                        "total_return_samples": len(ret_dates),
                        "latest_date": series[-1][0],
                        "latest": series[-1][1],
                        "mean": fmean(vals),
                        "min": min_v,
                        "min_date": min_d,
                        "max": max_v,
                        "max_date": max_d,
                    }
                )
            else:
                results.append(
                    {
                        "symbols": [sym_a, sym_b],
                        "window": window,
                        "rolling_points": 0,
                        "total_return_samples": len(ret_dates),
                        "latest_date": None,
                        "latest": None,
                        "mean": None,
                        "min": None,
                        "min_date": None,
                        "max": None,
                        "max_date": None,
                    }
                )
    return results


def compute_downside_correlations(
    histories: dict[str, dict[str, float]],
    positions: list[dict],
    threshold: float = 0.0,
    benchmark_prices: dict[str, float] | None = None,
) -> list[dict]:
    symbols = list(histories)
    if len(symbols) < 2:
        return []

    ref_returns: dict[tuple[str, str], float] = {}
    basis = "benchmark_down_days" if benchmark_prices is not None else "portfolio_down_days"
    if benchmark_prices is not None:
        bdays = sorted(benchmark_prices)
        for d0, d1 in zip(bdays, bdays[1:]):
            r_b = _safe_return(benchmark_prices[d0], benchmark_prices[d1])
            if r_b is not None:
                ref_returns[d0, d1] = r_b
    else:
        weight_map = {row["symbol"]: float(row["weight"]) for row in positions if row["symbol"] in histories}
        if len(weight_map) < len(positions):
            basis = "partial_portfolio_down_days"
        common = sorted(set.intersection(*(set(histories[s]) for s in symbols)))
        if len(common) >= 2:
            for d0, d1 in zip(common, common[1:]):
                port_ret = 0.0
                valid = True
                for s in symbols:
                    r_s = _safe_return(histories[s][d0], histories[s][d1])
                    if r_s is None:
                        valid = False
                        break
                    port_ret += weight_map[s] * r_s
                if valid:
                    ref_returns[d0, d1] = port_ret

    out = []
    for i, sym_a in enumerate(symbols):
        for sym_b in symbols[i + 1 :]:
            ret_dates, ra, rb = _pair_common_returns(histories[sym_a], histories[sym_b])
            down_a, down_b = [], []
            for d, va, vb in zip(ret_dates, ra, rb):
                ref = ref_returns.get(d)
                if ref is not None and ref < threshold:
                    down_a.append(va)
                    down_b.append(vb)
            out.append(
                {
                    "symbols": [sym_a, sym_b],
                    "correlation": _safe_pearson(down_a, down_b),
                    "downside_samples": len(down_a),
                    "total_return_samples": len(ret_dates),
                    "threshold": threshold,
                    "basis": basis,
                }
            )
    return out


def compute_risk_contribution(histories: dict[str, dict[str, float]], positions: list[dict]) -> dict | None:
    """Compute portfolio volatility, marginal risk contribution (MRC), and component risk contribution (CR)."""
    covered = [row for row in positions if row["symbol"] in histories]
    if len(covered) < 2:
        return None
    import numpy as np

    syms = [row["symbol"] for row in covered]
    common_days = sorted(set.intersection(*(set(histories[s]) for s in syms)))
    if len(common_days) < 4:
        return None

    ret_matrix = []
    for s in syms:
        h = histories[s]
        rets = []
        for d0, d1 in zip(common_days, common_days[1:]):
            r = _safe_return(h[d0], h[d1])
            if r is None:
                return None
            rets.append(r)
        ret_matrix.append(rets)
    mat = np.asarray(ret_matrix, dtype=np.float64)
    if mat.shape[1] < 3 or not np.isfinite(mat).all():
        return None

    # Mean rounding can give a constant series a spurious share of risk.
    mat[np.all(mat == mat[:, :1], axis=1)] = 0.0
    cov = np.cov(mat, ddof=1)
    if cov.ndim == 0 or not np.isfinite(cov).all():
        return None

    w = np.asarray([float(row["weight"]) for row in covered], dtype=np.float64)
    covered_weight = float(np.sum(w))
    if covered_weight <= 0:
        return None

    port_var = float(w @ cov @ w)
    if not math.isfinite(port_var) or port_var <= 0:
        return None
    port_vol = math.sqrt(port_var)
    mrc = (cov @ w) / port_vol
    cr = w * mrc
    cr_pct = cr / port_vol
    standalone_vols = np.sqrt(np.maximum(np.diag(cov), 0.0))

    return {
        "common_dates": len(common_days),
        "return_samples": int(mat.shape[1]),
        "covered_weight": covered_weight,
        "missing_symbols": [row["symbol"] for row in positions if row["symbol"] not in histories],
        "portfolio_daily_vol": port_vol,
        "portfolio_annualized_vol": port_vol * math.sqrt(252.0),
        "positions": [
            {
                "symbol": syms[i],
                "portfolio_weight": float(w[i]),
                "covered_weight": float(w[i] / covered_weight),
                "standalone_daily_vol": float(standalone_vols[i]),
                "mrc_daily": float(mrc[i]),
                "component_risk_daily": float(cr[i]),
                "risk_contribution_pct": float(cr_pct[i]),
            }
            for i in range(len(syms))
        ],
    }


def compute_style_exposure(style_exposures: list[dict], positions: list[dict], text_fn, number_fn) -> dict:
    """Aggregate explicit position-level style factor exposures by portfolio equity weight."""
    pos_weights = {row["symbol"]: float(row["weight"]) for row in positions}
    seen: set[str] = set()
    by_factor: dict[str, list[tuple[str, float, float]]] = {}
    for row in style_exposures:
        if not isinstance(row, dict):
            raise ValueError("style_exposures items must be objects")
        sym = text_fn(row.get("symbol"), "symbol")
        if sym not in pos_weights or sym in seen:
            raise ValueError(f"style_exposures symbol must match a unique position: {sym}")
        seen.add(sym)
        factors = row.get("factors")
        if not isinstance(factors, dict) or not factors:
            raise ValueError("style_exposures factors must be a non-empty object")
        for fname, fval in factors.items():
            fname = text_fn(fname, "factor")
            if fval is None:
                continue
            by_factor.setdefault(fname, []).append((sym, pos_weights[sym], number_fn(fval, fname)))

    all_symbols = set(pos_weights)
    return {
        fname: {
            "weighted_exposure": (weighted := sum(w * v for _, w, v in entries)),
            "covered_normalized_exposure": (weighted / cw) if (cw := sum(w for _, w, _ in entries)) > 0 else None,
            "covered_weight": cw,
            "missing_symbols": sorted(all_symbols - {s for s, _, _ in entries}),
        }
        for fname, entries in sorted(by_factor.items())
    }
