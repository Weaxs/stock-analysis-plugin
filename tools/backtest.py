#!/usr/bin/env python3
"""AlphaEvo — strategy backtesting engine with YAML DSL."""

import argparse
import json
import math
import os
import re
import sys
from bisect import bisect_left, bisect_right
from datetime import datetime, timedelta

import numpy as np
import pandas as pd
import yaml

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from _backtest_metrics import (
    compute_metrics,
    diagnose,
    diagnose_advanced,
    evaluate_result,
    sample_curve,
)
from _backtest_portfolio import (
    _canonical_symbol,
    simulate_portfolio,
)
from _backtest_portfolio import (
    _infer_currency as _infer_currency,
)
from _backtest_portfolio import (
    _parse_portfolio_config as _parse_portfolio_config,
)
from _backtest_portfolio import (
    _schedule_bucket as _schedule_bucket,
)
from _inproc import run_tool_fast as run_tool
from _stock_codes import detect_market
from _subproc import error_message, json_safe, utf8_stdio
from technical import (
    bollinger_series,
    ema_series,
    ma_series,
    macd_series,
    monthly_market_entry_series,
    monthly_momentum_series,
    rsi_series,
    trend_score_series,
)

# --------------- Strategy Loading ---------------


def load_strategy(path: str) -> dict:
    with open(path, encoding="utf-8") as f:
        strat = yaml.safe_load(f)
    params = strat.get("parameters", {})
    _resolve_refs(strat, params)
    return strat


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


# --------------- Data Fetching ---------------


def fetch_kline(
    symbol: str, start: str | None, end: str | None, include_warmup: bool = False, warmup_bars: int = 0
) -> pd.DataFrame:
    count = 500
    if start and end:
        d0 = datetime.strptime(start, "%Y-%m-%d")
        d1 = datetime.strptime(end, "%Y-%m-%d")
        count = max((datetime.now() - d0).days + 60, (d1 - d0).days + 60, 300)
    count += warmup_bars

    data = run_tool(
        "stock_data.py", ["kline", symbol, "--period", "daily", "--count", str(count)], preserve_errors=True
    )
    if data is None:
        raise RuntimeError(f"Failed to fetch kline for {symbol}")
    if isinstance(data, dict) and "error" in data:
        raise RuntimeError(data["error"])

    df = pd.DataFrame(data)
    for c in ["open", "high", "low", "close", "volume"]:
        if c in df.columns:
            df[c] = pd.to_numeric(df[c], errors="coerce")
    df["date"] = pd.to_datetime(df["date"], errors="coerce")
    df = df.sort_values("date").reset_index(drop=True)

    if start and not include_warmup:
        df = df[df["date"] >= start]
    if end:
        df = df[df["date"] <= end]
    return df.reset_index(drop=True)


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


# --------------- Simulation ---------------


def _validate_adjustment_basis(df: pd.DataFrame) -> None:
    if "adjusted" not in df:
        return
    bases = set(df["adjusted"].fillna("unknown").astype(str))
    if not bases or not bases <= {"qfq", "total_return", "none"}:
        raise ValueError("adjusted contains unknown adjustment basis; expected qfq, total_return or none")
    if len(bases) != 1:
        raise ValueError("adjusted must use a single adjustment basis: qfq, total_return or none")


def simulate(
    df: pd.DataFrame,
    strategy: dict,
    capital: float,
    symbol: str,
    *,
    entry_gate: pd.Series | None = None,
    start: str | None = None,
) -> dict:
    if not math.isfinite(capital) or capital <= 0:
        raise ValueError("capital must be finite and positive")
    _validate_adjustment_basis(df)
    if not np.isfinite(df["close"]).all() or (df["close"] <= 0).any():
        raise ValueError("backtest prices must be finite and positive")
    dates = pd.to_datetime(df["date"], errors="coerce")
    if dates.isna().any() or dates.duplicated().any() or not dates.is_monotonic_increasing:
        raise ValueError("backtest dates must be valid, unique and increasing")
    first_bar = 1
    if start is not None:
        start_date = pd.Timestamp(start)
        window_bars = np.flatnonzero((dates >= start_date).to_numpy())
        if pd.isna(start_date) or not len(window_bars):
            raise ValueError("start must be a valid date within the backtest data")
        first_bar = max(1, int(window_bars[0]))
    if entry_gate is not None:
        if not entry_gate.index.equals(df.index) or not (entry_gate.isna() | entry_gate.isin([True, False])).all():
            raise ValueError("entry_gate must contain aligned booleans or unavailable values")
        entry_gate = entry_gate.fillna(False).astype(bool).to_numpy()
    market = detect_market(symbol)
    lot_size = 100 if market == "A" else 1
    sim_cfg = strategy.get("simulation", {})
    execution = sim_cfg.get("execution", "next_open")
    if execution not in ("next_open", "same_close"):
        raise ValueError("simulation.execution must be next_open or same_close")
    if execution == "next_open" and ("open" not in df or not np.isfinite(df["open"]).all() or (df["open"] <= 0).any()):
        raise ValueError("next_open requires finite positive open prices")
    slippage = float(sim_cfg.get("slippage", 0.001))
    commission = float(sim_cfg.get("commission", 0.0015))
    tax_raw = sim_cfg.get("stamp_tax")  # sell-side only (e.g. A股印花税); absent/empty = 0 (disabled)
    stamp_tax = float(0.0 if tax_raw is None else tax_raw)
    for name, rate in (("slippage", slippage), ("commission", commission), ("stamp_tax", stamp_tax)):
        if not 0 <= rate < 1:
            raise ValueError(f"simulation.{name} must be a rate in [0, 1), got {rate}")
    if commission + stamp_tax >= 1:
        raise ValueError(f"simulation commission + stamp_tax must be < 1, got {commission + stamp_tax}")

    entry = strategy.get("entry", {})
    exit_ = strategy.get("exit", {})
    position_cfg = strategy.get("position", {})
    size_frac = float(position_cfg.get("size", 1.0))
    if not 0 <= size_frac <= 1:
        raise ValueError("position.size must be a fraction in [0, 1]")
    if position_cfg.get("max_positions", 1) != 1:
        raise ValueError("position.max_positions must be 1 for the single-position engine")
    stop_loss = float(exit_.get("stop_loss", -0.10))
    take_profit = float(exit_.get("take_profit", 0.50))
    ts_val = exit_.get("trailing_stop")
    trailing_stop = float(ts_val) if ts_val is not None else None
    if not math.isfinite(stop_loss) or stop_loss >= 0:
        raise ValueError("exit.stop_loss must be a finite negative fraction")
    if not math.isfinite(take_profit) or take_profit <= 0:
        raise ValueError("exit.take_profit must be a finite positive fraction")
    if trailing_stop is not None and (not math.isfinite(trailing_stop) or not 0 < trailing_stop < 1):
        raise ValueError("exit.trailing_stop must be a finite fraction in (0, 1)")

    entry_conditions = entry.get("conditions", [])
    entry_logic = entry.get("logic", "all")
    exit_conditions = exit_.get("conditions", [])
    exit_logic = exit_.get("logic", "any")
    for side, logic in (("entry", entry_logic), ("exit", exit_logic)):
        if logic not in ("all", "any"):
            raise ValueError(f"{side}.logic must be all or any")

    cache: dict = {}
    entry_compiled = [
        (series, cond["operator"], _condition_value(cond), label)
        for cond in entry_conditions
        for series, label in (_condition_series(df, cond, cache),)
    ]
    exit_compiled = [
        (series, cond["operator"], _condition_value(cond), label)
        for cond in exit_conditions
        for series, label in (_condition_series(df, cond, cache),)
    ]
    trades = []
    equity_curve = []
    holding = None
    cash = capital
    trade_id = 0
    commission_paid = 0.0
    stamp_tax_paid = 0.0
    pending = None
    blocked_orders = 0

    def tradable(row, side):
        if "volume" in row and (not pd.notna(row["volume"]) or row["volume"] <= 0):
            return False
        limit = row.get("limit_up" if side == "buy" else "limit_down")
        # shortcut: limits need supplied historical prices; add verified limit series before enforcing provider bars.
        return not (
            limit is not None
            and pd.notna(limit)
            and row.get("high") == row.get("low")
            and abs(float(row["high"]) - float(limit)) < 0.005
        )

    bars = df.to_dict("records")
    closes = df["close"].to_numpy()
    date_strings = [str(value.date()) if hasattr(value, "date") else str(value) for value in df["date"]]
    signal_dates = dates.dt.strftime("%Y-%m-%d").tolist()
    for i in range(first_bar, len(df)):
        row = bars[i]
        date_str = date_strings[i]
        signal_idx = i if execution == "same_close" else i - 1
        price = float(closes[signal_idx])
        fill_price = float(row["close"] if execution == "same_close" else row["open"])
        signal_date = signal_dates[signal_idx]

        if holding is None:
            hit, reason = _evaluate_compiled(entry_compiled, entry_logic, signal_idx)
            if pending:
                if hit:
                    reason, signal_date = pending
                else:
                    pending = None
            if entry_gate is not None and not entry_gate[signal_idx]:
                hit, pending = False, None
            if hit and not tradable(row, "buy"):
                pending = (reason, signal_date)
                blocked_orders += 1
            if hit and tradable(row, "buy"):
                pending = None
                buy_price = fill_price * (1 + slippage)
                buy_amount = cash * size_frac
                shares = int(buy_amount / (buy_price * (1 + commission)) / lot_size) * lot_size
                if shares <= 0:
                    equity_curve.append({"date": date_str, "equity": round(cash, 2)})
                    continue
                cost = shares * buy_price * (1 + commission)
                commission_paid += shares * buy_price * commission
                cash -= cost
                trade_id += 1
                holding = {
                    "id": trade_id,
                    "buy_date": date_str,
                    "buy_price": round(buy_price, 4),
                    "shares": shares,
                    "cost": cost,
                    "peak_close": float(row["close"]),
                }
                trades.append(
                    {
                        "id": trade_id,
                        "type": "buy",
                        "date": date_str,
                        "signal_date": signal_date,
                        "price": round(buy_price, 2),
                        "shares": shares,
                        "amount": round(cost, 2),
                        "reason": reason,
                    }
                )
        else:
            pnl_pct = (price - holding["buy_price"]) / holding["buy_price"]
            peak_close = max(holding["peak_close"], price)
            holding["peak_close"] = peak_close
            sell = False
            reason = ""

            if pnl_pct <= stop_loss:
                sell, reason = True, f"止损触发 ({round(pnl_pct * 100, 1)}% <= {round(stop_loss * 100, 1)}%)"
            elif trailing_stop is not None and price <= peak_close * (1 - trailing_stop):
                drawdown = (peak_close - price) / peak_close
                sell, reason = (
                    True,
                    f"移动止损触发 (较高点回撤 {round(drawdown * 100, 1)}% >= {round(trailing_stop * 100, 1)}%)",
                )
            elif pnl_pct >= take_profit:
                sell, reason = True, f"止盈触发 ({round(pnl_pct * 100, 1)}% >= {round(take_profit * 100, 1)}%)"
            elif exit_compiled:
                sell, reason = _evaluate_compiled(exit_compiled, exit_logic, signal_idx)

            if pending:
                sell, reason, signal_date = True, pending[0], pending[1]
            if sell and not tradable(row, "sell"):
                pending = (reason, signal_date)
                blocked_orders += 1
            if sell and tradable(row, "sell"):
                pending = None
                sell_price = fill_price * (1 - slippage)
                gross = holding["shares"] * sell_price
                proceeds = gross * (1 - commission - stamp_tax)
                commission_paid += gross * commission
                stamp_tax_paid += gross * stamp_tax
                cash += proceeds
                pnl = proceeds - holding["cost"]
                days = 0
                try:
                    d0 = datetime.strptime(holding["buy_date"], "%Y-%m-%d")
                    d1 = datetime.strptime(date_str, "%Y-%m-%d")
                    days = (d1 - d0).days
                except ValueError:
                    pass
                trade_id_sell = holding["id"]
                trades.append(
                    {
                        "id": trade_id_sell,
                        "type": "sell",
                        "date": date_str,
                        "signal_date": signal_date,
                        "price": round(sell_price, 2),
                        "shares": holding["shares"],
                        "amount": round(proceeds, 2),
                        "reason": reason,
                        "pnl": round(pnl, 2),
                        "pnl_pct": round(pnl / holding["cost"], 4),
                        "holding_days": days,
                    }
                )
                holding = None

        equity = cash
        if holding:
            equity += holding["shares"] * float(row["close"])
        equity_curve.append({"date": date_str, "equity": round(equity, 2)})

    if holding:
        last_price = float(closes[-1])
        equity = cash + holding["shares"] * last_price
        equity_curve[-1]["equity"] = round(equity, 2)

    return {
        "trades": trades,
        "equity_curve": equity_curve,
        "final_equity": equity_curve[-1]["equity"] if equity_curve else capital,
        "execution": {
            "model": execution,
            "blocked_orders": blocked_orders,
            "unfilled_order": pending is not None,
            "limitations": [
                "Stops are close signals, not intraday guaranteed stop prices",
                "Historical price limits are enforced only when limit_up/limit_down are supplied",
                "Queue priority, partial fills, market impact and settlement are not simulated",
                "Adjusted OHLC are synthetic prices; corporate actions and cash dividends are not simulated separately",
            ]
            + (
                ["same_close uses the signal day's close and can overstate executable returns"]
                if execution == "same_close"
                else []
            ),
        },
        "costs": {
            "slippage": slippage,
            "commission": commission,
            "stamp_tax": stamp_tax,
            "commission_paid": round(commission_paid, 2),
            "stamp_tax_paid": round(stamp_tax_paid, 2),
        },
    }


def simulate_monthly_market(
    df: pd.DataFrame, market: pd.DataFrame, capital: float, symbol: str, start: str, allocation: float = 1.0
) -> dict:
    """Fixed research protocol: three drifting sleeves, market-gated entries and explicit warmup."""
    if isinstance(allocation, bool) or not math.isfinite(allocation) or not 0 < allocation <= 1:
        raise ValueError("allocation must be finite and in (0, 1]")
    if not math.isfinite(capital) or capital <= 0:
        raise ValueError("capital must be finite and positive")
    start_date = pd.Timestamp(start)
    dates = pd.to_datetime(df["date"], errors="coerce")
    before = dates[(dates < start_date) & (df["volume"] > 0)] if "volume" in df else dates[dates < start_date]
    if pd.isna(start_date) or before.empty or not (dates >= start_date).any():
        raise ValueError("start requires both prehistory and evaluation bars")
    sleeve_capital = math.floor(capital * allocation / 3 * 100) / 100
    curves, trades, paid = [], [], 0.0
    for horizon in (21, 63, 252):
        gate = monthly_market_entry_series(df, market, horizon, activation=before.iloc[-1])
        condition = {"indicator": "monthly_momentum", "period": horizon, "value": 0}
        strategy = {
            "entry": {"conditions": [{**condition, "operator": ">"}]},
            "exit": {"conditions": [{**condition, "operator": "<"}], "stop_loss": -1, "take_profit": 1e9},
            "simulation": {"execution": "next_open", "commission": 0.001, "slippage": 0.001, "stamp_tax": 0},
        }
        result = simulate(df, strategy, sleeve_capital, symbol, entry_gate=gate)
        curves.append(pd.Series({row["date"]: row["equity"] for row in result["equity_curve"]}))
        trades.extend({**trade, "horizon": horizon} for trade in result["trades"])
        paid += result["costs"]["commission_paid"]
    total = pd.concat(curves, axis=1).sum(axis=1) + capital - sleeve_capital * 3
    return {
        "model": "monthly_momentum_market_entry",
        "validation_status": "not_validated",
        "experimental": True,
        "allocation": allocation,
        "start": str(start_date.date()),
        "warmup_start": str(dates.iloc[0].date()),
        "trades": sorted(trades, key=lambda trade: (trade["date"], trade["horizon"])),
        "equity_curve": [{"date": date, "equity": round(float(value), 2)} for date, value in total.items()],
        "final_equity": round(float(total.iloc[-1]), 2),
        "costs": {"commission": 0.001, "slippage": 0.001, "stamp_tax": 0, "commission_paid": round(paid, 2)},
    }


def _benchmark_comparison(
    symbol: str, start: str, end: str, strategy_return: float, execution: str = "next_open"
) -> dict:
    """Buy-and-hold benchmark over the same window; degrades to an error note on fetch failure."""
    try:
        df = fetch_kline(symbol, start, end)
        _validate_adjustment_basis(df)
    except Exception as e:
        return {"symbol": symbol, "error": error_message(e)}
    if len(df) < 2:
        return {"symbol": symbol, "error": f"Insufficient benchmark data: {len(df)} rows"}
    dates = pd.to_datetime(df["date"], errors="coerce")
    if dates.isna().any():
        return {"symbol": symbol, "error": "Benchmark dates must be valid"}
    actual_start, actual_end = str(dates.iloc[0].date()), str(dates.iloc[-1].date())
    if (actual_start, actual_end) != (start, end):
        return {
            "symbol": symbol,
            "error": f"Benchmark data covers {actual_start} to {actual_end}; requested {start} to {end}",
        }
    entry_column = "open" if execution == "next_open" else "close"
    first, last = float(df[entry_column].iloc[0]), float(df["close"].iloc[-1])
    if not all(math.isfinite(price) and price > 0 for price in (first, last)):
        return {"symbol": symbol, "error": "Benchmark first and last prices must be finite and positive"}
    total_return = (last - first) / first
    return {
        "symbol": symbol,
        "total_return": round(total_return, 4),
        "excess_return": round(strategy_return - total_return, 4),
    }


def run_backtest(strategy_path: str, symbol: str, start: str | None, end: str | None, capital: float) -> dict:
    strategy = load_strategy(strategy_path)

    if not end:
        end = datetime.now().strftime("%Y-%m-%d")
    if not start:
        start = (datetime.now() - timedelta(days=365)).strftime("%Y-%m-%d")

    symbols = [s.strip() for s in str(symbol).split(",") if s.strip()]
    if not symbols:
        return {"error": "At least one stock symbol is required"}
    use_portfolio = (
        len(symbols) > 1
        or bool(strategy.get("portfolio"))
        or bool(strategy.get("dca"))
        or (strategy.get("position") or {}).get("max_positions", 1) != 1
    )
    if use_portfolio and len(symbols) == 1 and not strategy.get("portfolio") and not strategy.get("dca"):
        # Keep single-symbol max_positions != 1 validation error in single-position simulate()
        use_portfolio = False

    if use_portfolio:
        from concurrent.futures import ThreadPoolExecutor

        # Validate canonical symbol uniqueness before issuing any fetches
        seen_canon: dict[str, str] = {}
        for sym in symbols:
            canon = _canonical_symbol(sym)
            if canon in seen_canon:
                return {"error": f"Duplicate instrument in portfolio: {seen_canon[canon]!r} and {sym!r}"}
            seen_canon[canon] = sym

        warmup = _strategy_warmup_bars(strategy)
        datasets: dict[str, pd.DataFrame] = {}
        coverage = {}
        with ThreadPoolExecutor(max_workers=min(len(symbols), 4)) as pool:
            fetched = {sym: pool.submit(fetch_kline, sym, start, end, True, warmup) for sym in symbols}
            for sym in symbols:
                df = fetched[sym].result()
                ev = df[(df["date"] >= start) & (df["date"] <= end)]
                if len(ev) < 30:
                    return {"error": f"Insufficient data for {sym}: {len(ev)} rows (need at least 30)"}
                datasets[sym] = df
                coverage[sym] = {
                    "start": ev["date"].iloc[0].date().isoformat(),
                    "end": ev["date"].iloc[-1].date().isoformat(),
                    "bars": len(ev),
                }
        requested_period = f"{start} to {end}"
        actual_start = min(item["start"] for item in coverage.values())
        actual_end = max(item["end"] for item in coverage.values())
        warnings = []
        if actual_start != start or actual_end != end:
            warnings.append(f"Actual data covers {actual_start} to {actual_end}; requested {requested_period}")
        for sym, item in coverage.items():
            if (item["start"], item["end"]) != (actual_start, actual_end):
                warnings.append(
                    f"{sym} coverage is {item['start']} to {item['end']}; portfolio is {actual_start} to {actual_end}"
                )
        execution = (strategy.get("simulation") or {}).get("execution", "next_open")
        sim = simulate_portfolio(datasets, strategy, capital, start=actual_start)
        warnings.extend(sim["warnings"])
        session_dates = [row["date"] for row in sim["equity_curve"]]
        for sym, item in coverage.items():
            span = bisect_right(session_dates, item["end"]) - bisect_left(session_dates, item["start"])
            missing = span - item["bars"]
            if missing > 0:
                warnings.append(f"{sym} has {missing} missing sessions within its data coverage")
        for holding in sim["final_holdings"]:
            if holding["price_date"] < actual_end:
                warnings.append(f"{holding['symbol']} uses a stale final mark from {holding['price_date']}")
        final = sim["final_equity"]
        total_in = sim["total_contributed"]
        has_dca = bool(sim.get("contributions"))
        risk_curve = sim["twr_curve"] if has_dca else sim["equity_curve"]
        metrics = compute_metrics(
            sim["trades"],
            sim["equity_curve"],
            total_in,
            final,
            actual_start,
            actual_end,
            risk_curve=risk_curve,
            risk_initial=capital,
            annual_return_basis=sim["time_weighted_return"] if has_dca else None,
        )
        if has_dca:
            metrics["time_weighted_return"] = sim["time_weighted_return"]
        allocation = sim["mode"] == "portfolio_allocation"
        result = {
            "strategy": strategy.get("name", "unnamed"),
            "symbol": symbol,
            "symbols": symbols,
            "mode": sim["mode"],
            "currency": sim["currency"],
            "period": f"{actual_start} to {actual_end}",
            "requested_period": requested_period,
            "warnings": warnings,
            "initial_capital": capital,
            "total_contributed": total_in,
            "data_coverage": coverage,
            "final_capital": final,
            "final_cash": sim["final_cash"],
            "final_holdings": sim["final_holdings"],
            "portfolio": sim["portfolio"],
            "costs": sim["costs"],
            "execution": sim["execution"],
            "metrics": metrics,
            "trades": sim["trades"],
            "equity_curve": sample_curve(sim["equity_curve"]),
            "diagnosis": diagnose(metrics, sim["trades"], allocation=allocation),
            "diagnostics": diagnose_advanced(metrics, sim["trades"], risk_curve, strategy, allocation=allocation),
        }
        if sim.get("contributions"):
            result["contributions"] = sim["contributions"]
        benchmark_symbol = strategy.get("benchmark")
        if benchmark_symbol:
            benchmark_start = sim["equity_curve"][0]["date"] if sim["equity_curve"] else actual_start
            comp_ret = sim["time_weighted_return"] if sim.get("contributions") else metrics["total_return"]
            result["benchmark"] = _benchmark_comparison(
                str(benchmark_symbol), benchmark_start, actual_end, comp_ret, execution
            )
        return result

    df = fetch_kline(symbol, start, end, True, _strategy_warmup_bars(strategy))
    evaluation = df[(df["date"] >= start) & (df["date"] <= end)]
    if len(evaluation) < 30:
        return {"error": f"Insufficient data: {len(evaluation)} rows (need at least 30)"}

    requested_period = f"{start} to {end}"
    actual_start = evaluation["date"].iloc[0].strftime("%Y-%m-%d")
    actual_end = evaluation["date"].iloc[-1].strftime("%Y-%m-%d")
    warnings = []
    if actual_start != start or actual_end != end:
        warnings.append(f"Actual data covers {actual_start} to {actual_end}; requested {requested_period}")
    start, end = actual_start, actual_end
    execution = strategy.get("simulation", {}).get("execution", "next_open")
    first_bar = max(1, int(df["date"].searchsorted(pd.Timestamp(start))))
    signal_idx = first_bar if execution == "same_close" else first_bar - 1
    warnings.extend(_entry_warmup_warnings(df, (strategy.get("entry") or {}).get("conditions", []), signal_idx, {}))
    sim = simulate(df, strategy, capital, symbol, start=start)
    final = sim["final_equity"]
    metrics = compute_metrics(sim["trades"], sim["equity_curve"], capital, final, start, end)

    result = {
        "strategy": strategy.get("name", "unnamed"),
        "symbol": symbol,
        "period": f"{start} to {end}",
        "requested_period": requested_period,
        "warnings": warnings,
        "initial_capital": capital,
        "final_capital": final,
        "costs": sim["costs"],
        "execution": sim["execution"],
        "metrics": metrics,
        "trades": sim["trades"],
        "equity_curve": sample_curve(sim["equity_curve"]),
        "diagnosis": diagnose(metrics, sim["trades"]),
        "diagnostics": diagnose_advanced(metrics, sim["trades"], sim["equity_curve"], strategy),
    }
    benchmark_symbol = strategy.get("benchmark")
    if benchmark_symbol:
        benchmark_start = sim["equity_curve"][0]["date"] if sim["equity_curve"] else start
        result["benchmark"] = _benchmark_comparison(
            str(benchmark_symbol), benchmark_start, end, metrics["total_return"], execution
        )
    return result


# --------------- Signal Evaluation ---------------


def _signal_context(df: pd.DataFrame) -> dict:
    """Precompute every indicator series the signal checkers need, once per
    evaluate_signal call (the old lambdas recomputed them per bar — O(n²))."""
    close = df["close"]
    return {
        "dif": compute_macd_dif(close),
        "dea": compute_macd_dea(close),
        "rsi14": compute_rsi(close, 14),
        "ma5": compute_ma(close, 5),
        "ma20": compute_ma(close, 20),
        "close": close,
        "high": df["high"],
        "low": df["low"],
        "volume": df["volume"],
    }


SIGNAL_DEFINITIONS = {
    "macd_golden_cross": lambda c, i: (
        i >= 1
        and float(c["dif"].iloc[i]) > float(c["dea"].iloc[i])
        and float(c["dif"].iloc[i - 1]) <= float(c["dea"].iloc[i - 1])
    ),
    "macd_death_cross": lambda c, i: (
        i >= 1
        and float(c["dif"].iloc[i]) < float(c["dea"].iloc[i])
        and float(c["dif"].iloc[i - 1]) >= float(c["dea"].iloc[i - 1])
    ),
    "rsi_oversold": lambda c, i: float(c["rsi14"].iloc[i]) < 30,
    "rsi_overbought": lambda c, i: float(c["rsi14"].iloc[i]) > 70,
    "breakout_20d": lambda c, i: (
        i >= 20
        and float(c["close"].iloc[i]) > float(c["high"].iloc[i - 20 : i].max())
        and float(c["close"].iloc[i - 1]) <= float(c["high"].iloc[i - 20 : i].max())
    ),
    "breakdown_20d": lambda c, i: (
        i >= 20
        and float(c["close"].iloc[i]) < float(c["low"].iloc[i - 20 : i].min())
        and float(c["close"].iloc[i - 1]) >= float(c["low"].iloc[i - 20 : i].min())
    ),
    "volume_surge": lambda c, i: (
        i >= 20 and float(c["volume"].iloc[i]) > 2.0 * float(c["volume"].iloc[i - 20 : i].mean())
    ),
    "ma_golden_cross": lambda c, i: (
        i >= 20
        and float(c["ma5"].iloc[i]) > float(c["ma20"].iloc[i])
        and float(c["ma5"].iloc[i - 1]) <= float(c["ma20"].iloc[i - 1])
    ),
    "ma_death_cross": lambda c, i: (
        i >= 20
        and float(c["ma5"].iloc[i]) < float(c["ma20"].iloc[i])
        and float(c["ma5"].iloc[i - 1]) >= float(c["ma20"].iloc[i - 1])
    ),
}


def evaluate_signal(symbol: str, signal_name: str, forward_days: list[int] = None, lookback: int = 250) -> dict:
    if forward_days is None:
        forward_days = [3, 5, 10]
    if signal_name not in SIGNAL_DEFINITIONS:
        return {"error": f"Unknown signal: {signal_name}. Available: {list(SIGNAL_DEFINITIONS.keys())}"}

    checker = SIGNAL_DEFINITIONS[signal_name]
    end = datetime.now().strftime("%Y-%m-%d")
    start = (datetime.now() - timedelta(days=int(lookback * 1.5))).strftime("%Y-%m-%d")
    df = fetch_kline(symbol, start, end)
    if len(df) < 30:
        return {"error": f"Insufficient data: {len(df)} rows"}

    max_fwd = max(forward_days)
    ctx = _signal_context(df)
    occurrences = []
    for i in range(20, len(df) - max_fwd):
        try:
            if checker(ctx, i):
                entry_price = float(df["close"].iloc[i])
                date_str = (
                    str(df["date"].iloc[i].date()) if hasattr(df["date"].iloc[i], "date") else str(df["date"].iloc[i])
                )
                fwd_returns = {}
                for fd in forward_days:
                    if i + fd < len(df):
                        fwd_price = float(df["close"].iloc[i + fd])
                        fwd_returns[f"return_{fd}d"] = round((fwd_price - entry_price) / entry_price * 100, 2)
                occurrences.append({"date": date_str, "price": round(entry_price, 2), **fwd_returns})
        except Exception:
            continue

    if not occurrences:
        return {"signal": signal_name, "symbol": symbol, "occurrences": 0, "note": "No signal found in period"}

    result = {"signal": signal_name, "symbol": symbol, "occurrences": len(occurrences)}
    for fd in forward_days:
        key = f"return_{fd}d"
        vals = [o[key] for o in occurrences if key in o]
        if vals:
            result[f"avg_return_{fd}d"] = round(np.mean(vals), 2)
            result[f"win_rate_{fd}d"] = round(sum(1 for v in vals if v > 0) / len(vals), 4)
    result["samples"] = occurrences[-10:]
    return result


def main():
    parser = argparse.ArgumentParser(description="AlphaEvo strategy backtester")
    sub = parser.add_subparsers(dest="command")

    p_run = sub.add_parser("run")
    p_run.add_argument("strategy", help="Path to strategy YAML file")
    p_run.add_argument("symbol", help="Stock symbol")
    p_run.add_argument("--start", help="Start date (YYYY-MM-DD)")
    p_run.add_argument("--end", help="End date (YYYY-MM-DD)")
    p_run.add_argument("--capital", type=float, default=1000000)

    p_eval = sub.add_parser("evaluate")
    p_eval.add_argument("result", help="Path to result JSON file")

    p_sig = sub.add_parser("evaluate_signal")
    p_sig.add_argument("symbol", help="Stock symbol")
    p_sig.add_argument("signal", help="Signal name (e.g. macd_golden_cross)")
    p_sig.add_argument("--forward", default="3,5,10", help="Comma-separated forward days")
    p_sig.add_argument("--lookback", type=int, default=250)

    args = parser.parse_args()
    if not args.command:
        parser.print_help()
        sys.exit(1)

    try:
        if args.command == "run":
            result = run_backtest(args.strategy, args.symbol, args.start, args.end, args.capital)
        elif args.command == "evaluate":
            result = evaluate_result(args.result)
        elif args.command == "evaluate_signal":
            fwd = [int(x) for x in args.forward.split(",")]
            result = evaluate_signal(args.symbol, args.signal, fwd, args.lookback)
        else:
            result = {"error": f"Unknown command: {args.command}"}
    except Exception as e:
        # A traceback would leave stdout empty; hosts need valid JSON even on failure.
        print(json.dumps({"error": error_message(e)}, ensure_ascii=False))
        sys.exit(1)

    print(json.dumps(json_safe(result), ensure_ascii=False, default=str))
    if "error" in result:
        sys.exit(1)


if __name__ == "__main__":
    utf8_stdio()
    main()
