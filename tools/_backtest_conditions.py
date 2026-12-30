"""Strategy parameters, indicators, condition evaluation and warmup shared by both simulators."""

import math
import re

import numpy as np
import pandas as pd
from technical import (
    bollinger_series,
    ema_series,
    ma_series,
    macd_series,
    monthly_momentum_series,
    rsi_series,
    trend_score_series,
)


def _resolve_refs(obj, params: dict):
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k == "benchmark":
                continue  # benchmark is a symbol string ("000300"), never a {param} reference
            if isinstance(v, str):
                obj[k] = _substitute(v, params)
            else:
                _resolve_refs(v, params)
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            if isinstance(v, str):
                obj[i] = _substitute(v, params)
            else:
                _resolve_refs(v, params)


def _substitute(s: str, params: dict):
    def _repl(m):
        key = m.group(1)
        val = params.get(key, m.group(0))
        return str(val)

    result = re.sub(r"\{(\w+)\}", _repl, s)
    try:
        return float(result) if "." in result else int(result)
    except (ValueError, TypeError):
        return result


# --------------- Indicators ---------------
#
# Series math lives in technical.py (ma_series/ema_series/macd_series/rsi_series/
# bollinger_series); warmup remains NaN so it cannot create trading conditions.


def compute_rsi(close: pd.Series, period: int = 14) -> pd.Series:
    return rsi_series(close, period)


# Pure aliases (identical signatures); the other wrappers below pick one leg of the MACD tuple.
compute_ma = ma_series
compute_ema = ema_series


def compute_macd_dif(close: pd.Series) -> pd.Series:
    return macd_series(close)[0]


def compute_macd_dea(close: pd.Series) -> pd.Series:
    return macd_series(close)[1]


def compute_macd_hist(close: pd.Series) -> pd.Series:
    return macd_series(close)[2]


def compute_volume_ratio(volume: pd.Series, period: int = 5) -> pd.Series:
    previous_average = ma_series(volume, period).shift(1)
    return volume / previous_average.replace(0, np.nan)


def compute_price_change(close: pd.Series) -> pd.Series:
    return close.pct_change() * 100


def compute_bollinger_position(close: pd.Series, period: int = 20) -> pd.Series:
    upper, mid, lower = bollinger_series(close, period)
    width = (upper - lower).replace(0, np.nan)
    return (close - lower) / width


def _resolve_ma_pair(fast: int | None, slow: int | None, period: int | None, default: tuple) -> tuple:
    """Explicit fast/slow periods win; a legacy encoded `period` (510 = MA5-MA10,
    500 = MA5-MA20 via the slow==0 → fast*4 fallback) still decodes for old YAMLs."""
    if fast is None and slow is None and period and period >= 100:
        fast, slow = period // 100, period % 100
        if slow == 0:
            slow = fast * 4
        return fast, slow
    return fast or default[0], slow or default[1]


def compute_ma_diff(
    close: pd.Series, period: int | None = None, fast: int | None = None, slow: int | None = None
) -> pd.Series:
    """Difference between two MAs. Prefer explicit fast/slow; `period` keeps the legacy encoding."""
    fast, slow = _resolve_ma_pair(fast, slow, period, (5, 20))
    return compute_ma(close, fast) - compute_ma(close, slow)


def compute_ema_diff(
    close: pd.Series, period: int | None = None, fast: int | None = None, slow: int | None = None
) -> pd.Series:
    fast, slow = _resolve_ma_pair(fast, slow, period, (12, 26))
    return compute_ema(close, fast) - compute_ema(close, slow)


CONDITION_OPERATORS = {">", "<", ">=", "<=", "==", "cross_above", "cross_below"}
DEFAULT_INDICATOR_PERIODS = {
    "rsi": 14,
    "ma": 20,
    "ema": 20,
    "monthly_momentum": 63,
    "volume_ratio": 5,
    "bollinger_position": 20,
}
DEFAULT_TREND_PERIODS = (20, 60, 14)


def get_indicator(
    df: pd.DataFrame, name: str, period: int | None = None, fast: int | None = None, slow: int | None = None
) -> pd.Series:
    close = df["close"]
    dispatch = {
        "rsi": lambda: compute_rsi(close, period or DEFAULT_INDICATOR_PERIODS["rsi"]),
        "ma": lambda: compute_ma(close, period or DEFAULT_INDICATOR_PERIODS["ma"]),
        "ema": lambda: compute_ema(close, period or DEFAULT_INDICATOR_PERIODS["ema"]),
        "macd_dif": lambda: compute_macd_dif(close),
        "macd_dea": lambda: compute_macd_dea(close),
        "macd": lambda: compute_macd_hist(close),
        "ma_diff": lambda: compute_ma_diff(close, period, fast, slow),
        "ema_diff": lambda: compute_ema_diff(close, period, fast, slow),
        "trend_score": lambda: trend_score_series(
            df,
            fast if fast is not None else DEFAULT_TREND_PERIODS[0],
            slow if slow is not None else DEFAULT_TREND_PERIODS[1],
            period if period is not None else DEFAULT_TREND_PERIODS[2],
        ),
        "monthly_momentum": lambda: monthly_momentum_series(
            df, period or DEFAULT_INDICATOR_PERIODS["monthly_momentum"]
        ),
        "volume_ratio": lambda: compute_volume_ratio(df["volume"], period or DEFAULT_INDICATOR_PERIODS["volume_ratio"]),
        "price_change": lambda: compute_price_change(close),
        "bollinger_position": lambda: compute_bollinger_position(
            close, period or DEFAULT_INDICATOR_PERIODS["bollinger_position"]
        ),
        "close": lambda: close,
        "volume": lambda: df["volume"].astype(float),
    }
    fn = dispatch.get(name.lower())
    if fn is None:
        raise ValueError(f"Unknown indicator: {name}")
    return fn()


# --------------- Condition Evaluation ---------------


def check_condition(series: pd.Series | np.ndarray, operator: str, value: float, idx: int) -> bool:
    if idx < 0 or idx >= len(series):
        return False
    values = series.iloc if isinstance(series, pd.Series) else series
    cur = float(values[idx])
    ops = {
        ">": cur > value,
        "<": cur < value,
        ">=": cur >= value,
        "<=": cur <= value,
        "==": abs(cur - value) < 1e-6,
    }
    if operator in ops:
        return ops[operator]
    if idx == 0:
        return False
    prev = float(values[idx - 1])
    if operator == "cross_above":
        return prev <= value and cur > value
    if operator == "cross_below":
        return prev >= value and cur < value
    return False


def _condition_parameters(cond: dict) -> tuple:
    values = []
    for key in ("period", "fast_period", "slow_period"):
        if key not in cond:
            values.append(None)
            continue
        value = cond[key]
        if isinstance(value, str) and re.fullmatch(r"[0-9]+", value):
            value = int(value)
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            raise ValueError(f"{key} must be a positive integer or integer string, got {value!r}")
        values.append(value)
    return tuple(values)


def _condition_value(cond: dict) -> float:
    raw = cond.get("value")
    if isinstance(raw, bool):
        raise ValueError(f"condition value must be a finite number, got {raw!r}")
    try:
        value = float(raw)
    except (TypeError, ValueError, OverflowError) as e:
        raise ValueError(f"condition value must be a finite number, got {raw!r}") from e
    if not math.isfinite(value):
        raise ValueError(f"condition value must be a finite number, got {raw!r}")
    return value


def _strategy_warmup_bars(strategy: dict) -> int:
    lookback = 0
    for side in ("entry", "exit"):
        for cond in strategy.get(side, {}).get("conditions", []):
            name = cond["indicator"].lower()
            period, fast, slow = _condition_parameters(cond)
            if name in ("ma_diff", "ema_diff"):
                defaults = (5, 20) if name == "ma_diff" else (12, 26)
                fast, slow = _resolve_ma_pair(fast, slow, period, defaults)
                bars = max(fast, slow)
            elif name == "trend_score":
                bars = max(slow or DEFAULT_TREND_PERIODS[1], (period or DEFAULT_TREND_PERIODS[2]) + 1)
            elif name in ("macd_dif", "macd_dea", "macd"):
                bars = 26 if name == "macd_dif" else 34
            elif name == "price_change":
                bars = 2
            else:
                bars = period or DEFAULT_INDICATOR_PERIODS.get(name, 1)
                if name in ("rsi", "monthly_momentum", "volume_ratio"):
                    bars += 1
            lookback = max(lookback, bars + (cond.get("operator") in ("cross_above", "cross_below")))
    return lookback


def _condition_series(df: pd.DataFrame, cond: dict, cache: dict) -> tuple[np.ndarray, str]:
    if cond.get("operator") not in CONDITION_OPERATORS:
        raise ValueError(f"Unknown condition operator: {cond.get('operator')}")
    ind_name = cond["indicator"]
    period, fast, slow = _condition_parameters(cond)
    cache_key = f"{ind_name}_{period}_{fast}_{slow}"
    if cache_key not in cache:
        cache[cache_key] = get_indicator(df, ind_name, period, fast, slow).to_numpy()
    label = f"{ind_name}({fast},{slow})" if fast or slow else f"{ind_name}({period})" if period else ind_name
    return cache[cache_key], label


def _check_compiled(series: np.ndarray, operator: str, value: float, idx: int) -> bool:
    if idx < 0 or idx >= len(series):
        return False
    cur = float(series[idx])
    if operator == ">":
        return cur > value
    if operator == "<":
        return cur < value
    if operator == ">=":
        return cur >= value
    if operator == "<=":
        return cur <= value
    if operator == "==":
        return abs(cur - value) < 1e-6
    if idx == 0:
        return False
    prev = float(series[idx - 1])
    if operator == "cross_above":
        return prev <= value and cur > value
    if operator == "cross_below":
        return prev >= value and cur < value
    return False


def _evaluate_compiled(compiled: list, logic: str, idx: int) -> tuple[bool, str]:
    if not compiled:
        return logic == "all", ""
    reasons = []
    if logic == "all":
        for series, op, val, label in compiled:
            if not _check_compiled(series, op, val, idx):
                return False, ""
            reasons.append(f"{label} = {round(float(series[idx]), 2)} {op} {val}")
        return True, "; ".join(reasons)
    for series, op, val, label in compiled:
        if _check_compiled(series, op, val, idx):
            reasons.append(f"{label} = {round(float(series[idx]), 2)} {op} {val}")
    return bool(reasons), "; ".join(reasons)


def evaluate_conditions(df: pd.DataFrame, conditions: list, logic: str, idx: int, cache: dict) -> tuple[bool, str]:
    compiled = [(*_condition_series(df, cond, cache), cond["operator"], _condition_value(cond)) for cond in conditions]
    return _evaluate_compiled([(s, op, val, label) for s, label, op, val in compiled], logic, idx)


def _entry_warmup_warnings(df: pd.DataFrame, conditions: list, signal_idx: int, cache: dict) -> list[str]:
    warnings = []
    for cond in conditions:
        series, label = _condition_series(df, cond, cache)
        indices = [signal_idx]
        if cond["operator"] in ("cross_above", "cross_below"):
            indices.append(signal_idx - 1)
        if any(idx < 0 or pd.isna(series[idx]) for idx in indices):
            signal_date = str(pd.Timestamp(df["date"].iloc[signal_idx]).date())
            warnings.append(
                f"Entry indicator is unavailable: {label} at first window signal {signal_date}; check warmup and data quality"
            )
    return warnings
