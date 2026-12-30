"""Single-position and monthly market-gated simulations."""

import math
from datetime import datetime

import numpy as np
import pandas as pd
from _backtest_conditions import _condition_series, _condition_value, _evaluate_compiled
from _price_data import series_basis
from _stock_codes import detect_market
from technical import monthly_market_entry_series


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
    basis = series_basis(df)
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
        "price_basis_by_symbol": {symbol: basis},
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
