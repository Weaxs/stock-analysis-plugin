"""Performance metrics, trade diagnostics, and curve sampling for AlphaEvo backtests."""

import json
import math
from datetime import datetime

import numpy as np
import pandas as pd

MIN_DIAGNOSTIC_TRADES = 5


def compute_metrics(
    trades: list,
    equity_curve: list,
    initial: float,
    final: float,
    start: str,
    end: str,
    *,
    risk_curve: list | None = None,
    risk_initial: float | None = None,
    annual_return_basis: float | None = None,
) -> dict:
    sell_trades = [t for t in trades if t["type"] == "sell"]
    total_trades = len(sell_trades)
    winning = [t for t in sell_trades if t.get("pnl", 0) > 0]
    losing = [t for t in sell_trades if t.get("pnl", 0) <= 0]

    total_return = (final - initial) / initial if initial else 0
    try:
        d0 = datetime.strptime(start, "%Y-%m-%d")
        d1 = datetime.strptime(end, "%Y-%m-%d")
        years = (d1 - d0).days / 365.25
    except (ValueError, TypeError):
        years = 1
    ann_source = annual_return_basis if annual_return_basis is not None else total_return
    annual_return = (1 + ann_source) ** (1 / max(years, 0.01)) - 1 if ann_source > -1 else ann_source

    curve_for_risk = risk_curve if risk_curve is not None else equity_curve
    base_for_risk = risk_initial if risk_initial is not None else initial
    equities = pd.Series([base_for_risk, *[e["equity"] for e in curve_for_risk]], dtype=float)
    peak = equities.cummax()
    dd = (equities - peak) / peak
    max_drawdown = float(dd.min()) if len(dd) > 0 else 0

    daily_returns = equities.pct_change().dropna()
    if len(daily_returns) > 1 and daily_returns.std() > 0:
        sharpe = (daily_returns.mean() - 0.03 / 252) / daily_returns.std() * math.sqrt(252)
    else:
        sharpe = 0

    win_rate = len(winning) / total_trades if total_trades else 0
    avg_win = np.mean([t["pnl"] for t in winning]) if winning else 0
    avg_loss = abs(np.mean([t["pnl"] for t in losing])) if losing else 0
    pl_ratio = avg_win / avg_loss if avg_loss > 0 else float("inf")
    if not winning:
        pl_ratio = float("nan")

    avg_days = np.mean([t.get("holding_days", 0) for t in sell_trades]) if sell_trades else 0

    max_cw = max_cl = cw = cl = 0
    for t in sell_trades:
        if t.get("pnl", 0) > 0:
            cw += 1
            cl = 0
        else:
            cl += 1
            cw = 0
        max_cw = max(max_cw, cw)
        max_cl = max(max_cl, cl)

    return {
        "total_return": round(total_return, 4),
        "annual_return": round(annual_return, 4),
        "max_drawdown": round(max_drawdown, 4),
        "sharpe_ratio": round(sharpe, 2),
        "win_rate": round(win_rate, 4),
        "profit_loss_ratio": round(pl_ratio, 2),
        "total_trades": total_trades,
        "winning_trades": len(winning),
        "losing_trades": len(losing),
        "avg_holding_days": round(avg_days, 1),
        "max_consecutive_wins": max_cw,
        "max_consecutive_losses": max_cl,
    }


def diagnose(metrics: dict, trades: list | None = None, *, allocation: bool = False) -> dict:
    strengths, weaknesses, suggestions = [], [], []
    total = metrics["total_trades"]
    plr = metrics["profit_loss_ratio"]
    sells = [t for t in trades or [] if t.get("type") == "sell"]
    no_losses = (
        metrics.get("losing_trades") == 0
        or plr == math.inf
        # A saved report serializes non-finite ratios to null. Wins exclude the no-winner case.
        or (
            trades is None
            and plr is None
            and (metrics.get("winning_trades") or 0) > 0
            and (metrics.get("losing_trades") or 0) > 0
        )
        or (len(sells) == total and all(t.get("pnl") is not None and t["pnl"] >= 0 for t in sells))
    )
    if total and no_losses:
        weaknesses.append("缺少实际亏损样本，无法估计平均亏损")
    if total < MIN_DIAGNOSTIC_TRADES:
        if total:
            weaknesses.append("平仓样本不足，暂不评价策略优劣")
        elif any(t.get("type") == "buy" for t in trades or []):
            weaknesses.append("有买入但未平仓，暂无已实现交易样本")
        else:
            weaknesses.append("无交易" if trades == [] else "无平仓记录")
        return {"strengths": [], "weaknesses": weaknesses, "suggestions": ["延长回测周期后再评估"]}
    wr = metrics["win_rate"]
    if wr >= 0.6:
        strengths.append(f"胜率较高 ({round(wr * 100, 1)}%)")
    elif wr < 0.4:
        weaknesses.append(f"胜率偏低 ({round(wr * 100, 1)}%)")

    if not no_losses and plr is not None and math.isfinite(plr):
        if plr >= 2:
            strengths.append(f"盈亏比优秀 ({plr}:1)")
        elif plr < 1:
            weaknesses.append(f"盈亏比不足 ({plr}:1)")
            if not allocation:
                suggestions.append("考虑提高止盈目标或收紧止损")

    mdd = abs(metrics["max_drawdown"])
    if mdd > 0.2:
        weaknesses.append(f"最大回撤较大 ({round(mdd * 100, 1)}%)")
        if not allocation:
            suggestions.append("建议增加止损保护或减小仓位比例")
    elif mdd < 0.1:
        strengths.append(f"回撤控制良好 ({round(mdd * 100, 1)}%)")

    sr = metrics["sharpe_ratio"]
    if sr > 1.5:
        strengths.append(f"夏普比率优秀 ({sr})")
    elif sr < 0.5:
        weaknesses.append(f"风险调整收益较低（夏普={sr}）")

    return {"strengths": strengths, "weaknesses": weaknesses, "suggestions": suggestions}


def diagnose_advanced(
    metrics: dict, trades: list, equity_curve: list, strategy: dict, *, allocation: bool = False
) -> dict:
    """Extra agent-friendly diagnostics: failure reason, regime fit, parameter hints."""
    exit_cfg = strategy.get("exit") or {}
    sl_val = exit_cfg.get("stop_loss")
    stop_loss = float(sl_val) if sl_val is not None else -0.10
    tp_val = exit_cfg.get("take_profit")
    take_profit = float(tp_val) if tp_val is not None else 0.50

    total = metrics.get("total_trades", 0)
    win_rate = metrics.get("win_rate", 0)
    plr = metrics.get("profit_loss_ratio")
    low_plr = plr is not None and math.isfinite(plr) and plr < 1 and metrics.get("losing_trades") != 0
    mdd = abs(metrics.get("max_drawdown", 0))
    total_return = metrics.get("total_return", 0)

    # trade_count_quality
    if total < MIN_DIAGNOSTIC_TRADES:
        trade_count_quality = "too_low"
    elif total < 15:
        trade_count_quality = "marginal"
    else:
        trade_count_quality = "sufficient"

    # main_failure_reason — pick the most impactful weakness
    sell_trades = [t for t in trades if t.get("type") == "sell"]
    fixed_hits = sum(
        1
        for t in sell_trades
        if (t.get("reason") or "").startswith(("stop_loss", "止损触发"))
        or (
            not t.get("reason")
            and sl_val is not None
            and t.get("pnl_pct") is not None
            and t["pnl_pct"] <= stop_loss + 0.005
        )
    )
    trailing_hits = sum((t.get("reason") or "").startswith("移动止损触发") for t in sell_trades)
    stop_ratio = (fixed_hits + trailing_hits) / max(1, len(sell_trades))

    main_failure_reason = None
    if trade_count_quality == "too_low":
        return {
            "trade_count_quality": trade_count_quality,
            "main_failure_reason": None,
            "regime_fit": "unknown",
            "stop_loss_hit_ratio": round(stop_ratio, 2),
            "suggested_parameter_changes": [],
        }
    if total_return < 0:
        if stop_ratio > 0.5:
            main_failure_reason = "止损频繁触发，可能过紧或市场震荡不匹配"
        elif allocation:
            main_failure_reason = None
        elif win_rate < 0.35:
            main_failure_reason = "胜率过低，入场信号质量差"
        elif low_plr:
            main_failure_reason = "盈亏比不足，盈利未能覆盖亏损"
        else:
            main_failure_reason = "整体信号频次或时机不佳"
    elif mdd > 0.25:
        main_failure_reason = "收益为正但回撤过大，风险控制不足"

    # regime_fit — infer from equity curve shape
    regime_fit = "unknown"
    if len(equity_curve) >= 3:
        # split into halves, compare
        mid = len(equity_curve) // 2
        first = equity_curve[mid]["equity"]
        last = equity_curve[-1]["equity"]
        start_v = equity_curve[0]["equity"]
        first_half = (first - start_v) / start_v if start_v else 0
        second_half = (last - first) / first if first else 0
        if first_half > 0.05 and second_half > 0.05:
            regime_fit = "consistent_across_periods"
        elif first_half > 0.05 and second_half < -0.02:
            regime_fit = "better_in_early_period"
        elif first_half < -0.02 and second_half > 0.05:
            regime_fit = "better_in_late_period"
        elif win_rate > 0.5 and total_return > 0:
            regime_fit = "better_in_trend_market"
        else:
            regime_fit = "regime_dependent"

    # suggested_parameter_changes
    suggestions = []
    if fixed_hits > len(sell_trades) / 2 and total_return < 0 and (not allocation or sl_val is not None):
        suggestions.append(
            {
                "parameter": "exit.stop_loss",
                "from": stop_loss,
                "to": round(stop_loss * 1.5, 3),
                "reason": "止损过紧，被震荡打出",
            }
        )
    if low_plr and win_rate > 0.4 and (not allocation or tp_val is not None):
        suggestions.append(
            {
                "parameter": "exit.take_profit",
                "from": take_profit,
                "to": round(take_profit * 1.3, 3),
                "reason": "止盈过早，盈亏比偏低",
            }
        )
    if mdd > 0.25 and not allocation:
        suggestions.append(
            {
                "parameter": "position.size",
                "from": None,
                "to": None,
                "reason": "回撤大，考虑降低仓位比例",
            }
        )

    return {
        "trade_count_quality": trade_count_quality,
        "main_failure_reason": main_failure_reason,
        "regime_fit": regime_fit,
        "stop_loss_hit_ratio": round(stop_ratio, 2),
        "suggested_parameter_changes": suggestions,
    }


def sample_curve(curve: list, max_points: int = 200) -> list:
    if len(curve) <= max_points:
        return curve
    step = len(curve) / max_points
    indices = [int(i * step) for i in range(max_points)]
    if indices[-1] != len(curve) - 1:
        indices.append(len(curve) - 1)
    return [curve[i] for i in indices]


def evaluate_result(path: str) -> dict:
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    trades = data.get("trades", [])
    curve = data.get("equity_curve", [])
    initial = data.get("initial_capital", 1000000)
    final = data.get("final_capital", initial)
    period = data.get("period", "unknown")
    parts = period.split(" to ") if " to " in period else [period, period]
    metrics = data.get("metrics")
    if metrics is None:
        metrics = compute_metrics(trades, curve, initial, final, parts[0], parts[1])
    data["metrics"] = metrics
    allocation = data.get("mode") == "portfolio_allocation"
    data["diagnosis"] = diagnose(metrics, data.get("trades"), allocation=allocation)
    if isinstance(data.get("diagnostics"), dict):
        # Saved reports lack the strategy parameters and may contain only a sampled curve.
        if metrics["total_trades"] < MIN_DIAGNOSTIC_TRADES:
            current = diagnose_advanced(metrics, trades, [], {}, allocation=allocation)
            sells = [t for t in trades if t.get("type") == "sell"]
            if "trades" not in data or len(sells) != metrics["total_trades"] or any(not t.get("reason") for t in sells):
                current["stop_loss_hit_ratio"] = None
            data["diagnostics"].update(current)
            data["diagnostics_source"] = "recomputed"
        else:
            data["diagnostics_source"] = "saved"
    return data
