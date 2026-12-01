#!/usr/bin/env python3
"""Causal minute-bar support observation for an existing A-share position."""

import json
import math
import sys
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from statistics import mean, median

from _subproc import JsonArgumentParser, json_safe, utf8_stdio

CST = timezone(timedelta(hours=8))
MISSING_ORDER_INPUTS = {
    "benchmark_or_sector_minute_coverage_missing",
    "position_costs_or_target_missing",
    "price_limits_missing",
}
THRESHOLDS = {
    "atr_bars": 14,
    "volume_baseline_bars": 20,
    "new_low_bars": 5,
    "break_atr_multiple": 0.5,
    "break_volume_ratio": 1.5,
    "bounce_volume_ratio": 1.2,
    "hold_bars": 2,
    "min_aggression_ratio": 0.10,
    "time_stop_bars": 5,
}


@dataclass(frozen=True)
class Bar:
    end: datetime
    open: float
    high: float
    low: float
    close: float
    volume: int
    amount: float | None


def number(value, label, *, minimum=0, maximum=None, integer=False):
    if (
        type(value) not in (int, float)
        or not math.isfinite(value)
        or value < minimum
        or (maximum is not None and value > maximum)
        or (integer and int(value) != value)
    ):
        raise ValueError(f"invalid {label}")
    return int(value) if integer else float(value)


def price(value, label):
    return number(value, label, minimum=0.000001)


def time(value):
    if not isinstance(value, str):
        raise ValueError("timestamps must be ISO 8601 with UTC offset")
    ts = datetime.fromisoformat(value[:-1] + "+00:00" if value.endswith("Z") else value)
    if ts.tzinfo is None:
        raise ValueError("timestamps must include a UTC offset")
    return ts.astimezone(CST)


def array(value, label):
    if not isinstance(value, list) or any(not isinstance(item, dict) for item in value):
        raise ValueError(f"{label} must be an array of objects")
    return value


def session_grid(day, minutes):
    return [
        datetime.combine(day, datetime.min.time(), CST) + timedelta(minutes=end)
        for start, finish in ((570, 690), (780, 900))
        for end in range(start + minutes, finish + 1, minutes)
    ]


def parse_bars(rows):
    bars = []
    for row in rows:
        volume = number(row.get("volume"), "volume (shares)", integer=True)
        amount = None if row.get("amount") is None else number(row["amount"], "amount (CNY)")
        bar = Bar(
            time(row.get("timestamp")),
            price(row.get("open"), "open"),
            price(row.get("high"), "high"),
            price(row.get("low"), "low"),
            price(row.get("close"), "close"),
            volume,
            amount,
        )
        if bar.low > min(bar.open, bar.close) or bar.high < max(bar.open, bar.close):
            raise ValueError("OHLC prices fall outside the bar range")
        if amount is not None:
            if not volume and amount:
                raise ValueError("positive amount with zero volume")
            if volume and not bar.low - 0.005 <= amount / volume <= bar.high + 0.005:
                raise ValueError("amount/volume falls outside the bar range; check CNY and shares units")
        bars.append(bar)
    if any(a.end >= b.end for a, b in zip(bars, bars[1:])):
        raise ValueError("bars must be unique and in ascending timestamp order")
    return bars


def tick_volumes(data, bars, step):
    ticks = data.get("ticks")
    if ticks is None:
        return None
    if not isinstance(data.get("tick_side_basis"), str) or not data["tick_side_basis"].strip():
        raise ValueError("tick_side_basis must describe the supplied trade-side classification")
    sides = {}
    for row in array(ticks, "ticks"):
        ts = time(row.get("timestamp"))
        side = row.get("side")
        if side not in ("buy", "sell", "unknown"):
            raise ValueError("tick side must be buy, sell or unknown")
        volume = number(row.get("volume"), "tick volume (shares)", minimum=1, integer=True)
        if not bars[0].end - step < ts <= bars[-1].end:
            raise ValueError("tick timestamp lies outside supplied bars")
        volumes = sides.setdefault(ts, {"buy": 0, "sell": 0, "unknown": 0})
        volumes[side] += volume
    result = []
    times = iter(sorted(sides))
    ts = next(times, None)
    for bar in bars:
        totals = {"buy": 0, "sell": 0, "unknown": 0}
        while ts is not None and ts <= bar.end:
            if ts <= bar.end - step:
                raise ValueError("tick timestamp lies outside supplied bars")
            for side, volume in sides[ts].items():
                totals[side] += volume
            ts = next(times, None)
        if sum(totals.values()) > bar.volume:
            raise ValueError("tick volume exceeds bar volume; check coverage and units")
        result.append(totals)
    return result


def benchmark(data, field, bars):
    if data.get(field) is None:
        return None
    prices = {}
    for row in array(data[field], field):
        ts = time(row.get("timestamp"))
        if ts in prices:
            raise ValueError(f"duplicate timestamps in {field}")
        prices[ts] = price(row.get("close"), field)
    expected = [b.end for b in bars]
    matched = [ts for ts in expected if ts in prices]
    return {
        "matched_bars": len(matched),
        "complete": len(matched) == len(expected),
        "window_return": (
            prices[expected[-1]] / prices[expected[0]] - 1
            if len(expected) >= 2 and len(matched) == len(expected)
            else None
        ),
    }


def divide(num, den):
    return num / den if den > 0 else None


def order_terms(order):
    if order is None:
        return None
    if not isinstance(order, dict):
        raise ValueError("order must be an object")
    values = {
        key: number(order.get(key), key, minimum=minimum, maximum=maximum, integer=integer)
        for key, minimum, maximum, integer in (
            ("base_shares", 1, None, True),
            ("sellable_shares", 0, None, True),
            ("lot_size", 1, None, True),
            ("cash", 0, None, False),
            ("buy_fee_bps", 0, 1000, False),
            ("sell_fee_bps", 0, 1000, False),
            ("minimum_fee", 0, None, False),
            ("slippage_bps", 0, 1000, False),
        )
    }
    if values["sellable_shares"] > values["base_shares"]:
        raise ValueError("sellable_shares cannot exceed base_shares")
    return values


def fill_price(px, terms, side):
    sign = 1 if side == "buy" else -1
    return px * (1 + sign * terms["slippage_bps"] / 10000)


def fill_cash(px, qty, terms, side):
    fill = fill_price(px, terms, side)
    gross = fill * qty
    fee = max(terms["minimum_fee"], gross * terms[f"{side}_fee_bps"] / 10000)
    return fill, gross + fee if side == "buy" else gross - fee


def paired_quantity(entry, stop, target, terms):
    lot = terms["lot_size"]
    cash = terms["cash"]
    # Allow rounding from price multiplication and fee addition at the exact cash boundary.
    cash_limit = cash + 2 * math.ulp(cash)
    low, high = 0, terms["sellable_shares"] // lot
    while low < high:
        lots = (low + high + 1) // 2
        _, cost = fill_cash(entry, lots * lot, terms, "buy")
        if cost <= cash_limit:
            low = lots
        else:
            high = lots - 1
    qty = low * lot
    if qty <= 0:
        return None
    _, cost = fill_cash(entry, qty, terms, "buy")
    _, profit_proceeds = fill_cash(target, qty, terms, "sell")
    _, stop_proceeds = fill_cash(stop, qty, terms, "sell")
    reward, risk = profit_proceeds - cost, cost - stop_proceeds
    if reward <= 0 or risk <= 0 or reward < risk:
        return None
    return {"buy_shares": qty, "sell_shares": qty, "net_reward": reward, "net_risk": risk, "reward_risk": reward / risk}


def down_volume(bars, index):
    volumes = []
    for j in range(index, 0, -1):
        if bars[j].close >= bars[j - 1].close:
            break
        volumes.append(bars[j].volume)
    return mean(volumes) if volumes else None


def candidate_states(bars, step, support, ticks):
    """Evaluate only closed bars. Each fixed support produces at most one attempt per session."""
    price_amount = volume = 0
    used_proxy = False
    ranges = []
    atr_bars = THRESHOLDS["atr_bars"]
    baseline_bars = THRESHOLDS["volume_baseline_bars"]
    low_bars = THRESHOLDS["new_low_bars"]
    attempt = None
    for i, bar in enumerate(bars):
        prev = bars[i - 1].close if i else bar.open
        tr = max(bar.high - bar.low, abs(bar.high - prev), abs(bar.low - prev))
        atr = mean(ranges[-atr_bars:]) if len(ranges) >= atr_bars else None
        ranges.append(tr)
        baseline = median(b.volume for b in bars[i - baseline_bars : i]) if i >= baseline_bars else None
        sell_ratio = divide(bar.volume, baseline) if baseline and bar.close < prev else None
        used_proxy |= bar.volume > 0 and bar.amount is None
        amount = bar.amount if bar.amount is not None else (bar.high + bar.low + bar.close) / 3 * bar.volume
        price_amount += amount
        volume += bar.volume
        vwap = divide(price_amount, volume)
        distance = (bar.low - support["price"]) / support["price"]
        levels = {
            "atr_14": atr,
            "sell_volume_baseline": baseline,
            "sell_volume_ratio": sell_ratio,
            "vwap": vwap,
            "cumulative_volume": volume,
            "cumulative_vwap_numerator": price_amount,
            "close_position": divide(bar.close - bar.low, bar.high - bar.low),
            "distance_to_support": distance,
            "new_low_count": sum(
                bars[j].low < min(b.low for b in bars[max(0, j - low_bars) : j])
                for j in range(max(1, i - low_bars + 1), i + 1)
            ),
            "reclaim_vwap": bar.close > vwap if vwap is not None else None,
        }
        state, level = "Setup", "none"
        if not atr or not baseline or vwap is None:
            level = "unavailable"
        if (
            attempt is None
            and level != "unavailable"
            and bar.volume > 0
            and bar.end - step >= support["as_of"]
            and bar.low <= support["price"]
        ):
            attempt = {
                "index": i,
                "low": bar.low,
                "stop": support["price"] - THRESHOLDS["break_atr_multiple"] * atr,
                "down_average": down_volume(bars, i),
                "trigger": None,
                "accepted": None,
                "failed": None,
                "hold": None,
                "continued": False,
                "bounce_sum": 0,
                "bounce_count": 0,
            }

        levels.update(
            recovery=divide(bar.close - bar.low, vwap - bar.low) if vwap is not None else None,
            repair_recovery=None,
            bounce_volume_ratio=None,
            hold_vwap=None,
            aggression_ratio=None,
            aggressive_buy_volume=None,
            aggressive_sell_volume=None,
            unclassified_volume=None,
        )
        assumption = "price_volume_proxy"
        if attempt is not None:
            trigger = attempt["trigger"]
            if bar.volume and (
                bar.low < attempt["stop"] or (distance < 0 and (sell_ratio or 0) >= THRESHOLDS["break_volume_ratio"])
            ):
                attempt["failed"] = attempt["failed"] or "support_broken"
            if bar.volume and i > attempt["index"] and bar.low < attempt["low"]:
                if trigger is not None:
                    attempt["failed"] = attempt["failed"] or "new_low_after_trigger"
                if trigger is None:
                    attempt.update(low=bar.low, down_average=down_volume(bars, i), bounce_sum=0, bounce_count=0)
            if bar.volume and i > attempt["index"] and bar.low >= attempt["low"] and bar.close > prev:
                attempt["bounce_sum"] += bar.volume
                attempt["bounce_count"] += 1
            if vwap is not None:
                levels["repair_recovery"] = divide(bar.close - attempt["low"], vwap - attempt["low"])

            if (
                trigger is None
                and not attempt["failed"]
                and bar.volume > 0
                and levels["reclaim_vwap"]
                and levels["repair_recovery"] is not None
            ):
                trigger = attempt["trigger"] = i

            if trigger is not None and i > trigger:
                if (not bar.volume or not levels["reclaim_vwap"]) and i <= trigger + THRESHOLDS["hold_bars"]:
                    attempt["hold"] = False
                    attempt["failed"] = attempt["failed"] or (
                        "no_trades_during_confirmation" if not bar.volume else "vwap_lost_during_confirmation"
                    )
                if i == trigger + THRESHOLDS["hold_bars"] and attempt["hold"] is None:
                    attempt["hold"] = True
                    if not attempt["failed"]:
                        attempt["accepted"] = i
                if bar.volume and not levels["reclaim_vwap"] and attempt["accepted"] is not None:
                    attempt["failed"] = attempt["failed"] or "vwap_lost_after_confirmation"
                attempt["continued"] |= bar.volume > 0 and bar.close > bars[trigger].high
                if i >= trigger + THRESHOLDS["time_stop_bars"] and not attempt["continued"]:
                    attempt["failed"] = attempt["failed"] or "time_stop"

            # Freeze the volume and tick evidence at the confirmation bar.
            if attempt["accepted"] is None or i == attempt["accepted"]:
                bounce_mean = divide(attempt["bounce_sum"], attempt["bounce_count"])
                attempt["bounce_ratio"] = (
                    divide(bounce_mean, attempt["down_average"]) if bounce_mean and attempt["down_average"] else None
                )
            levels["bounce_volume_ratio"] = attempt["bounce_ratio"]
            levels["down_phase_mean_volume"] = attempt["down_average"]
            levels["hold_vwap"] = attempt["hold"]
            if ticks is not None and trigger is not None:
                end = attempt["accepted"] if attempt["accepted"] is not None else i
                buy = sum(t["buy"] for t in ticks[trigger : end + 1])
                sell = sum(t["sell"] for t in ticks[trigger : end + 1])
                total = sum(b.volume for b in bars[trigger : end + 1])
                ratio = divide(buy - sell, buy + sell) if buy + sell == total else None
                levels.update(
                    aggressive_buy_volume=buy,
                    aggressive_sell_volume=sell,
                    unclassified_volume=total - buy - sell,
                    aggression_ratio=ratio,
                )
                assumption = "classified_trades" if ratio is not None else "incomplete_trade_sides"

            if attempt["failed"]:
                state, level = "Failure", "none"
            elif attempt["accepted"] is not None:
                state, level = "Acceptance", "weak"
                if (attempt["bounce_ratio"] or 0) >= THRESHOLDS["bounce_volume_ratio"] and (
                    ticks is None or (levels["aggression_ratio"] or 0) >= THRESHOLDS["min_aggression_ratio"]
                ):
                    level = "strong"
            elif trigger is not None:
                state, level = "Trigger", "weak"
            else:
                level = "watch"
        yield {
            "state": state,
            "support_level": level,
            "as_of": bar.end.isoformat(),
            "metrics": levels,
            "evidence_basis": assumption,
            "vwap_basis": "ohlcv_typical_price_proxy" if used_proxy else "turnover_divided_by_volume",
            "setup": {"touch_at": bars[attempt["index"]].end.isoformat()} if attempt else None,
            "trigger": {"at": bars[trigger].end.isoformat()} if attempt and trigger is not None else None,
            "acceptance": (
                {"at": bars[attempt["accepted"]].end.isoformat()}
                if attempt and attempt["accepted"] is not None
                else None
            ),
            "invalidation": (
                {"stop_price": attempt["stop"], "reason": attempt["failed"]} if attempt is not None else None
            ),
            "time_stop": {
                "bars_after_trigger": THRESHOLDS["time_stop_bars"],
                "requires_close_above_trigger_high": True,
            },
        }


def validated_price_limits(value, bars):
    if value is None:
        return None
    if not isinstance(value, dict):
        raise ValueError("price_limits must be an object")
    lower, upper = price(value.get("lower"), "lower price limit"), price(value.get("upper"), "upper price limit")
    if lower >= upper or any(bar.low < lower or bar.high > upper for bar in bars):
        raise ValueError("bar prices inconsistent with stated price limits")
    return {"lower": lower, "upper": upper}


def session_period(data):
    if not isinstance(data, dict) or data.get("market", "A") != "A":
        raise ValueError("only A-share minute sessions are supported")
    period = data.get("period", "1m")
    if period not in ("1m", "5m"):
        raise ValueError("period must be 1m or 5m")
    return period


def analyze(data, *, snapshots=None):
    period = session_period(data)
    minutes = int(period[0])
    step = timedelta(minutes=minutes)
    bars = parse_bars(array(data.get("bars", []), "bars"))
    result = {
        "market": "A",
        "period": period,
        "timezone": "Asia/Shanghai",
        "trade_date": bars[0].end.date().isoformat() if bars else None,
        "as_of": bars[-1].end.isoformat() if bars else None,
        "state": "Setup",
        "support_level": "unavailable",
        "data_complete_through_as_of": False,
        "session_complete": False,
        "quantity": None,
        "setup": None,
        "trigger": None,
        "acceptance": None,
        "invalidation": None,
        "thresholds": THRESHOLDS,
        "metrics": {"aggression_ratio": None},
        "no_trade_conditions": [],
    }
    if not bars:
        result["no_trade_conditions"] = ["minute_bars_missing"]
        return result
    if bars[0].end.date() != bars[-1].end.date():
        raise ValueError("analyze accepts one trading session")
    grid = session_grid(bars[0].end.date(), minutes)
    if [b.end for b in bars] != grid[: len(bars)]:
        result["no_trade_conditions"] = ["missing_or_unaligned_session_bars"]
        return result
    result.update(data_complete_through_as_of=True, session_complete=len(bars) == len(grid))
    support = data.get("support")
    if support is None:
        result["no_trade_conditions"] = ["predeclared_support_missing"]
        return result
    if not isinstance(support, dict) or support.get("basis") not in (
        "platform",
        "intraday_low",
        "daily_ma5",
        "daily_ma10",
        "minute_ma5",
        "minute_ma10",
        "vwap",
    ):
        raise ValueError("support.basis must identify a platform, prior intraday low, daily/minute MA5/MA10 or VWAP")
    support = {
        "basis": support["basis"],
        "price": price(support.get("price"), "support price"),
        "as_of": time(support.get("as_of")),
    }
    if support["as_of"] > bars[-1].end:
        raise ValueError("support timestamp is after the data cutoff")
    ticks = tick_volumes(data, bars, step)
    for snapshot in candidate_states(bars, step, support, ticks):
        result.update(snapshot)
        if snapshots is not None:
            snapshots.append(snapshot)
    result["support"] = {**support, "as_of": support["as_of"].isoformat()}
    if ticks is not None:
        result["tick_side_basis"] = data["tick_side_basis"]
    result["market_context"] = {
        "benchmark": benchmark(data, "benchmark_bars", bars),
        "sector": benchmark(data, "sector_bars", bars),
    }
    if "daily_ma5" in data:
        result["daily_ma5"] = price(data["daily_ma5"], "daily_ma5")
        result["above_daily_ma5"] = bars[-1].close > result["daily_ma5"]
    if result["support_level"] == "unavailable":
        result["no_trade_conditions"].append("atr_volume_or_vwap_warmup_insufficient")
    result["minute_ma5"] = mean(b.close for b in bars[-5:]) if len(bars) >= 5 else None
    result["minute_ma10"] = mean(b.close for b in bars[-10:]) if len(bars) >= 10 else None
    terms = order_terms(data.get("order"))
    limits = validated_price_limits(data.get("price_limits"), bars)
    result["price_limits"] = limits
    conditions = result["no_trade_conditions"]
    accepted = result.get("acceptance")
    if result["support_level"] != "strong":
        conditions.append("strong_acceptance_missing")
    elif accepted["at"] != result["as_of"]:
        conditions.append("acceptance_already_observed")
    if len(bars) >= len(grid) - 1:
        conditions.append("insufficient_time_to_pair_before_close")
    if any(context is None or not context["complete"] for context in result["market_context"].values()):
        conditions.append("benchmark_or_sector_minute_coverage_missing")
    if result.get("above_daily_ma5") is False:
        conditions.append("below_daily_ma5")
    if terms is None or data.get("target_price") is None:
        conditions.append("position_costs_or_target_missing")
    if limits is None:
        conditions.append("price_limits_missing")
    target = price(data["target_price"], "target_price") if data.get("target_price") is not None else None
    if not conditions:
        stop = result["invalidation"]["stop_price"]
        lower, upper = limits["lower"], limits["upper"]
        close = bars[-1].close
        if (
            stop <= math.nextafter(lower, math.inf)
            or not stop < target <= upper
            or fill_price(stop, terms, "sell") < lower
            or fill_price(close, terms, "buy") > upper
        ):
            conditions.append("price_limits_block_trade_plan")
        else:
            if stop < close < target:
                result["quantity"] = paired_quantity(close, stop, target, terms)
            if result["quantity"] is None:
                conditions.append("insufficient_lot_cash_or_net_reward_to_risk")
    return result


def executable_open(bar, terms, side, lower, upper):
    blocked_at_limit = bar.open >= upper if side == "buy" else bar.open <= lower
    return bar.volume > 0 and not blocked_at_limit and lower <= fill_price(bar.open, terms, side) <= upper


def simulated_fill(bar, qty, terms, side, lower, upper):
    if bar.volume < qty or not executable_open(bar, terms, side, lower, upper):
        return None
    fill, cash = fill_cash(bar.open, qty, terms, side)
    return {"bar_end": bar.end.isoformat(), "price": fill, "cash": cash}


def replay_session(data, terms):
    period = int(session_period(data)[0])
    rows = data["bars"]
    bars = parse_bars(rows)
    if bars[0].end.date() != bars[-1].end.date():
        raise ValueError("replay accepts one trading session per entry")
    grid = session_grid(bars[0].end.date(), period)
    report = {
        "date": bars[0].end.date().isoformat(),
        "regime": data.get("regime", "unknown"),
        "status": "no_signal",
        "session_complete": False,
    }
    for i, bar in enumerate(bars):
        if i == len(grid) or bar.end != grid[i]:
            report["data_gap_at"] = (grid[i] if i < len(grid) else bar.end).isoformat()
            bars = bars[:i]
            if not bars:
                report["status"] = "unavailable"
                return report, None
            support = data.get("support")
            if isinstance(support, dict) and time(support.get("as_of")) > bars[-1].end:
                report.update(status="unavailable", reasons=["support_not_known_before_data_gap"])
                return report, None
            data = {**data, "bars": rows[:i]}
            if data.get("ticks") is not None:
                data["ticks"] = [
                    tick for tick in array(data["ticks"], "ticks") if time(tick.get("timestamp")) <= bars[-1].end
                ]
            break
    snapshots = []
    observation = analyze(data, snapshots=snapshots)
    report["session_complete"] = observation["session_complete"] and "data_gap_at" not in report
    missing_inputs = MISSING_ORDER_INPUTS.intersection(observation["no_trade_conditions"])
    if missing_inputs:
        report["missing_inputs"] = sorted(missing_inputs)
    hit = next((i for i, s in enumerate(snapshots) if s["support_level"] == "strong"), None)
    if hit is None:
        if observation["support_level"] == "unavailable" or not observation["data_complete_through_as_of"]:
            report["status"] = "unavailable"
        return report, None
    prefix = {**data, "bars": data["bars"][: hit + 1], "order": terms}
    if data.get("ticks") is not None:
        prefix["ticks"] = [tick for tick in data["ticks"] if time(tick["timestamp"]) <= bars[hit].end]
    signal = analyze(prefix)
    report["signal_at"] = signal["as_of"]
    if signal["quantity"] is None:
        reasons = signal["no_trade_conditions"]
        status = "price_limits_missing" if "price_limits_missing" in reasons else "no_trade"
        report.update(status=status, reasons=reasons)
        return report, None
    if hit + 1 >= len(bars):
        report["status"] = "entry_bar_missing"
        return report, None

    lower, upper = signal["price_limits"]["lower"], signal["price_limits"]["upper"]
    stop, target = signal["invalidation"]["stop_price"], data["target_price"]
    entry = None
    report["status"] = "entry_unfilled"
    last_entry = min(len(bars), len(grid) - 1)
    for entry_index in range(hit + 1, last_entry):
        if snapshots[entry_index - 1]["state"] == "Failure":
            break
        entry_bar = bars[entry_index]
        if not executable_open(entry_bar, terms, "buy", lower, upper):
            continue
        paired = paired_quantity(entry_bar.open, stop, target, terms) if stop < entry_bar.open < target else None
        if paired is None:
            report["status"] = "entry_outside_risk_budget"
            return report, None
        qty = min(signal["quantity"]["buy_shares"], paired["buy_shares"])
        entry = simulated_fill(entry_bar, qty, terms, "buy", lower, upper)
        if entry is not None:
            break
    if entry is None:
        return report, None

    trade = {"date": report["date"], "regime": report["regime"], "entry": entry, "buy_shares": qty}
    exit_reason = None
    trade_curve = []
    last_session_bar = grid[-1]
    for i in range(entry_index, len(bars)):
        bar = bars[i]
        if bar.end == last_session_bar:
            exit_reason = exit_reason or "session_close"
        if exit_reason:
            exit_fill = simulated_fill(bar, qty, terms, "sell", lower, upper)
            if exit_fill:
                pnl = exit_fill["cash"] - entry["cash"]
                trade_curve.append(pnl)
                trade.update(exit=exit_fill, sell_shares=qty, net_pnl=pnl, exit_reason=exit_reason, curve=trade_curve)
                report["status"] = "paired"
                return report, trade
        trade_curve.append(bar.close * qty - entry["cash"])
        if exit_reason is None:
            if snapshots[i]["state"] == "Failure" or (bar.volume and bar.close <= stop):
                exit_reason = snapshots[i]["invalidation"]["reason"] or "support_stop"
            elif bar.volume and bar.close >= target:
                exit_reason = "target_close"

    trade.update(
        exit=None,
        sell_shares=0,
        net_pnl=None,
        unpaired_shares=qty,
        mark_to_market=trade_curve[-1],
        exit_reason=exit_reason,
        curve=trade_curve,
    )
    report["status"] = "unpaired"
    return report, trade


def trade_metrics(trades, cash):
    pnl = [t["net_pnl"] for t in trades if t["net_pnl"] is not None]
    wins = [p for p in pnl if p > 0]
    losses = [-p for p in pnl if p < 0]
    streak = longest = 0
    for value in pnl:
        streak = streak + 1 if value < 0 else 0
        longest = max(longest, streak)
    equity = peak = cash if cash is not None else 0.0
    drawdown = 0.0
    for trade in trades:
        for value in trade["curve"]:
            marked = equity + value
            peak = max(peak, marked)
            if peak > 0:
                drawdown = max(drawdown, (peak - marked) / peak)
        equity += trade["net_pnl"] if trade["net_pnl"] is not None else trade["mark_to_market"]
    return {
        "starting_cash_cny": cash,
        "total_trades": len(pnl),
        "unpaired_trades": len(trades) - len(pnl),
        "win_rate": len(wins) / len(pnl) if pnl else None,
        "profit_loss_ratio": mean(wins) / mean(losses) if wins and losses else None,
        "expectancy_cny": mean(pnl) if pnl else None,
        "net_realized_pnl_cny": sum(pnl),
        "max_drawdown": drawdown if trades and cash else None,
        "max_consecutive_losses": longest,
    }


def validation_status(metrics, reports):
    incomplete = {
        "unavailable",
        "price_limits_missing",
        "entry_bar_missing",
        "unpaired",
        "skipped_after_unpaired_trade",
    }
    if metrics["total_trades"] < 30 or any(
        not row.get("session_complete") or row["status"] in incomplete or row.get("missing_inputs") for row in reports
    ):
        return "unverified"
    return "sample_screen_passed"


def backtest(data):
    period = session_period(data)
    terms = order_terms(data.get("order"))
    if terms is None:
        raise ValueError("backtest requires order and costs")
    split = data.get("out_of_sample_from")
    if not isinstance(split, str):
        raise ValueError("backtest requires out_of_sample_from (YYYY-MM-DD)")
    split = date.fromisoformat(split).isoformat()
    sessions = array(data.get("sessions"), "sessions")
    reports, trades = [], []
    starting_cash = {}
    previous = ""
    halted = False
    cash = float(terms["cash"])
    for session in sessions:
        first = array(session.get("bars"), "session bars")
        if not first:
            raise ValueError("each replay session needs a dated minute bar")
        day = time(first[0].get("timestamp")).date().isoformat()
        if day <= previous:
            raise ValueError("backtest sessions must be unique and in ascending date order")
        previous = day
        regime = session.get("regime", "unknown")
        if not isinstance(regime, str) or not regime:
            raise ValueError("regime must be a nonempty label known before entry")
        sample = "in_sample" if day < split else "out_of_sample"
        starting_cash.setdefault(sample, None if halted else cash)
        if halted:
            reports.append({"date": day, "regime": regime, "status": "skipped_after_unpaired_trade"})
            continue
        report, trade = replay_session({"period": period, **session, "order": terms}, {**terms, "cash": cash})
        reports.append(report)
        if trade:
            trades.append(trade)
            if trade["net_pnl"] is None:
                halted = True
            else:
                cash += trade["net_pnl"]

    samples = {}
    for name, predicate in (("in_sample", lambda day: day < split), ("out_of_sample", lambda day: day >= split)):
        selected = [t for t in trades if predicate(t["date"])]
        rows = [r for r in reports if predicate(r["date"])]
        sample_cash = starting_cash.get(name)
        metrics = trade_metrics(selected, sample_cash)
        reports_by_regime = defaultdict(list)
        trades_by_regime = defaultdict(list)
        for row in rows:
            reports_by_regime[row["regime"]].append(row)
        for trade in selected:
            trades_by_regime[trade["regime"]].append(trade)
        by_regime = {}
        for regime, regime_reports in sorted(reports_by_regime.items()):
            regime_metrics = trade_metrics(trades_by_regime.get(regime, []), sample_cash)
            by_regime[regime] = {
                **regime_metrics,
                "validation_status": "unverified"
                if regime == "unknown"
                else validation_status(regime_metrics, regime_reports),
            }
        samples[name] = {
            "sessions": len(rows),
            "metrics": metrics,
            "validation_status": validation_status(metrics, rows),
            "by_regime": by_regime,
        }
    for trade in trades:
        del trade["curve"]
    return {
        "market": "A",
        "out_of_sample_from": split,
        "thresholds": THRESHOLDS,
        "samples": samples,
        "sessions": reports,
        "trades": trades,
        "limitations": [
            "Buy first, then sell the same quantity from the previously sellable base position.",
            "Entry retries on later bar opens while support holds and risk permits; exits also use later bar opens. "
            "Volume checks are a capacity proxy. Queue, latency, "
            "partial fills, intrabar ordering and market impact are not modeled.",
            "Drawdown uses each sample's starting cash and minute closes, excluding base-position price P&L. "
            "Regime slices include only trades in the selected regime, with the same sample starting cash.",
            "Thresholds are fixed research candidates. The split does not establish that inputs were chosen ex ante.",
        ],
    }


def main():
    utf8_stdio()
    parser = JsonArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    commands = {"analyze": analyze, "backtest": backtest}
    for command in commands:
        p = sub.add_parser(command)
        p.add_argument("--input", type=Path, help="JSON file; defaults to stdin")
    args = parser.parse_args()
    try:
        data = json.loads(args.input.read_text(encoding="utf-8") if args.input else sys.stdin.read())
        result = commands[args.command](data)
    except (ValueError, OSError, OverflowError) as exc:
        result = {"error": str(exc) if isinstance(exc, ValueError) else "unable to read or process intraday input"}
    print(json.dumps(json_safe(result), ensure_ascii=False, allow_nan=False))
    return int("error" in result)


if __name__ == "__main__":
    sys.exit(main())
