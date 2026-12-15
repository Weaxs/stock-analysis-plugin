"""Multi-asset portfolio, DCA, and rebalancing simulation for AlphaEvo backtests."""

import contextlib
import math
import re
from datetime import date, datetime

import numpy as np
import pandas as pd
from stock_data import detect_market


def _backtest_helpers():
    import sys

    mod = sys.modules.get("tools.backtest") or sys.modules.get("backtest")
    if mod is None:
        import backtest as mod
    return mod


_BIWEEKLY_ANCHOR = date(1970, 1, 5)  # Monday epoch for continuous 14-day buckets across year boundaries


def _schedule_bucket(ts: pd.Timestamp, frequency: str):
    if frequency == "weekly":
        iso = ts.isocalendar()
        return (int(iso.year), int(iso.week))
    if frequency == "biweekly":
        return (ts.date() - _BIWEEKLY_ANCHOR).days // 14
    if frequency == "monthly":
        return (ts.year, ts.month)
    if frequency == "quarterly":
        return (ts.year, (ts.month - 1) // 3)
    raise ValueError(f"Unsupported schedule frequency: {frequency}")


def _canonical_symbol(symbol: str) -> str:
    raw = str(symbol).strip()
    upper = raw.upper()
    # A-share explicit indices keep lowercase prefix (sh000xxx / sz399xxx)
    if re.fullmatch(r"(?:SH000|SZ399)\d{3}", upper):
        return upper.lower()
    # A-share stocks / ETFs: sh600519 and 600519 refer to the same instrument
    m_cn = re.fullmatch(r"(?:SH|SZ|BJ)(\d{6})", upper)
    if m_cn:
        return m_cn.group(1)
    # HK stocks / ETFs: 700.HK / 0700.HK / 00700.HK refer to the same instrument
    m_hk = re.fullmatch(r"0*(\d{1,5})\.HK", upper)
    if m_hk:
        return f"{int(m_hk.group(1)):05d}.HK"
    return upper


def _infer_currency(symbol: str, market: str, df: pd.DataFrame) -> str | None:
    if "currency" in df.columns:
        vals = {str(v).strip().upper() for v in df["currency"].dropna().tolist() if str(v).strip()}
        if len(vals) > 1:
            raise ValueError(f"Mixed currencies within dataset for {symbol}: {sorted(vals)}")
        if len(vals) == 1:
            return next(iter(vals))
    if market == "A":
        return "CNY"
    if market == "US":
        return "USD"
    if market == "JP":
        return "JPY"
    if market == "KR":
        return "KRW"
    if market == "TW":
        return "TWD"
    if market == "HK":
        # HKEX Stock Code Allocation Plan:
        # 80000-89999 = RMB counters; USD ETF / L&I counters = 9000-9599, 9700-9849, 41500-41599.
        # Main-board equities in 9600-9699 (e.g. 9618.HK) and 9850-9999 (e.g. 9988.HK) trade in HKD.
        m = re.fullmatch(r"0*(\d{1,5})\.HK", _canonical_symbol(symbol))
        if m:
            code = int(m.group(1))
            if 80000 <= code <= 89999:
                return "CNY"
            if (9000 <= code <= 9599) or (9700 <= code <= 9849) or (41500 <= code <= 41599):
                return "USD"
            return "HKD"
    return None


def _parse_portfolio_config(strategy: dict, symbols: list[str], *, signal_mode: bool = False) -> dict:
    portfolio_cfg = strategy.get("portfolio") or {}
    pos_cfg = strategy.get("position") or {}
    dca_cfg = strategy.get("dca") or {}

    rebalance = str(portfolio_cfg.get("rebalance", "none")).lower()
    if rebalance not in ("none", "weekly", "monthly", "quarterly"):
        raise ValueError("portfolio.rebalance must be one of none, weekly, monthly, quarterly")
    if signal_mode and rebalance != "none":
        raise ValueError(
            "portfolio.rebalance is only supported in allocation mode (omit entry.conditions or set rebalance: none)"
        )

    weighting = str(portfolio_cfg.get("weighting", "equal")).lower()
    if weighting not in ("equal", "custom"):
        raise ValueError("portfolio.weighting must be equal or custom")

    if weighting == "custom":
        raw_weights = portfolio_cfg.get("weights")
        if not isinstance(raw_weights, dict) or not raw_weights:
            raise ValueError("portfolio.weights must be a non-empty mapping when weighting=custom")
        norm_weights: dict[str, float] = {}
        for raw_k, raw_v in raw_weights.items():
            key = _canonical_symbol(str(raw_k))
            if key in norm_weights:
                raise ValueError(f"Duplicate weight entry after symbol normalization: {raw_k!r}")
            w = float(raw_v)
            if not math.isfinite(w) or w < 0:
                raise ValueError(f"portfolio.weights[{raw_k}] must be a non-negative finite number")
            norm_weights[key] = w
        weights = {sym: norm_weights.get(_canonical_symbol(sym), 0.0) for sym in symbols}
        total_w = sum(weights.values())
        if not (0 < total_w <= 1.0001):
            raise ValueError(f"portfolio.weights sum must be in (0, 1], got {round(total_w, 4)}")
    else:
        w = 1.0 / len(symbols)
        weights = {sym: w for sym in symbols}

    drift = portfolio_cfg.get("drift_threshold")
    if drift is not None:
        drift = float(drift)
        if not math.isfinite(drift) or not 0 < drift < 1:
            raise ValueError("portfolio.drift_threshold must be in (0, 1)")

    size_frac = float(pos_cfg.get("size", 1.0))
    if not math.isfinite(size_frac) or not 0 <= size_frac <= 1:
        raise ValueError("position.size must be a fraction in [0, 1]")

    max_positions = portfolio_cfg.get("max_positions", pos_cfg.get("max_positions", len(symbols)))
    if isinstance(max_positions, bool) or not isinstance(max_positions, int) or max_positions <= 0:
        raise ValueError("max_positions must be a positive integer")

    dca = None
    if dca_cfg:
        freq = str(dca_cfg.get("frequency", "monthly")).lower()
        if freq not in ("weekly", "biweekly", "monthly", "quarterly"):
            raise ValueError("dca.frequency must be weekly, biweekly, monthly, or quarterly")
        amt = float(dca_cfg.get("amount", 0))
        if not math.isfinite(amt) or amt <= 0:
            raise ValueError("dca.amount must be a finite positive number")
        dca = {"frequency": freq, "amount": amt}

    return {
        "rebalance": rebalance,
        "weighting": weighting,
        "weights": weights,
        "drift_threshold": drift,
        "size": size_frac,
        "max_positions": max_positions,
        "dca": dca,
    }


def simulate_portfolio(
    datasets: dict[str, pd.DataFrame],
    strategy: dict,
    capital: float,
    *,
    start: str | None = None,
) -> dict:
    """Multi-asset portfolio simulation with optional periodic rebalancing, DCA, and multi-position signals."""
    bt = _backtest_helpers()
    if not datasets:
        raise ValueError("datasets must contain at least one symbol")
    if not math.isfinite(capital) or capital <= 0:
        raise ValueError("capital must be finite and positive")

    symbols = list(datasets.keys())
    seen_canon: dict[str, str] = {}
    for sym in symbols:
        canon = _canonical_symbol(sym)
        if canon in seen_canon:
            raise ValueError(f"Duplicate instrument in portfolio: {seen_canon[canon]!r} and {sym!r}")
        seen_canon[canon] = sym

    markets = {detect_market(sym) for sym in symbols}
    if len(markets) > 1:
        raise ValueError(f"Portfolio symbols must belong to a single market/currency, got {sorted(markets)}")
    market = next(iter(markets))
    currencies = {_infer_currency(sym, market, datasets[sym]) for sym in symbols}
    if len(currencies) > 1 or None in currencies:
        raise ValueError(
            f"Portfolio symbols must share a single verified quote currency, got {sorted(map(str, currencies))}"
        )
    currency = next(iter(currencies))
    lot_size = 100 if market == "A" else 1

    sim_cfg = strategy.get("simulation") or {}
    execution = sim_cfg.get("execution", "next_open")
    if execution not in ("next_open", "same_close"):
        raise ValueError("simulation.execution must be next_open or same_close")
    slippage = float(sim_cfg.get("slippage", 0.001))
    commission = float(sim_cfg.get("commission", 0.0015))
    tax_raw = sim_cfg.get("stamp_tax")
    stamp_tax = float(0.0 if tax_raw is None else tax_raw)
    for name, rate in (("slippage", slippage), ("commission", commission), ("stamp_tax", stamp_tax)):
        if not 0 <= rate < 1:
            raise ValueError(f"simulation.{name} must be a rate in [0, 1), got {rate}")
    if commission + stamp_tax >= 1:
        raise ValueError(f"simulation commission + stamp_tax must be < 1, got {commission + stamp_tax}")

    entry_cfg = strategy.get("entry") or {}
    exit_cfg = strategy.get("exit") or {}
    entry_conditions = entry_cfg.get("conditions") or []
    entry_logic = entry_cfg.get("logic", "all")
    exit_conditions = exit_cfg.get("conditions") or []
    exit_logic = exit_cfg.get("logic", "any")
    for side, logic in (("entry", entry_logic), ("exit", exit_logic)):
        if logic not in ("all", "any"):
            raise ValueError(f"{side}.logic must be all or any")

    signal_mode = bool(entry_conditions)
    cfg = _parse_portfolio_config(strategy, symbols, signal_mode=signal_mode)

    # Preserve single-symbol signal defaults (-0.10 / +0.50) in signal mode; disabled in pure allocation mode unless explicit
    if signal_mode:
        stop_loss = float(exit_cfg.get("stop_loss", -0.10))
        take_profit = float(exit_cfg.get("take_profit", 0.50))
    else:
        stop_loss = (
            float(exit_cfg["stop_loss"]) if "stop_loss" in exit_cfg and exit_cfg["stop_loss"] is not None else None
        )
        take_profit = (
            float(exit_cfg["take_profit"])
            if "take_profit" in exit_cfg and exit_cfg["take_profit"] is not None
            else None
        )
    ts_val = exit_cfg.get("trailing_stop")
    trailing_stop = float(ts_val) if ts_val is not None else None
    if stop_loss is not None and (not math.isfinite(stop_loss) or stop_loss >= 0):
        raise ValueError("exit.stop_loss must be a finite negative fraction")
    if take_profit is not None and (not math.isfinite(take_profit) or take_profit <= 0):
        raise ValueError("exit.take_profit must be a finite positive fraction")
    if trailing_stop is not None and (not math.isfinite(trailing_stop) or not 0 < trailing_stop < 1):
        raise ValueError("exit.trailing_stop must be a finite fraction in (0, 1)")

    # Validate each dataset and build date maps + indicator caches
    per_sym: dict[str, dict] = {}
    all_dates: set[pd.Timestamp] = set()
    for sym, raw_df in datasets.items():
        df = raw_df.copy().reset_index(drop=True)
        bt._validate_adjustment_basis(df)
        if not np.isfinite(df["close"]).all() or (df["close"] <= 0).any():
            raise ValueError(f"backtest prices for {sym} must be finite and positive")
        if execution == "next_open" and (
            "open" not in df or not np.isfinite(df["open"]).all() or (df["open"] <= 0).any()
        ):
            raise ValueError(f"next_open requires finite positive open prices for {sym}")
        dates = pd.to_datetime(df["date"], errors="coerce")
        if dates.isna().any() or dates.duplicated().any() or not dates.is_monotonic_increasing:
            raise ValueError(f"backtest dates for {sym} must be valid, unique and increasing")
        cache: dict = {}
        for cond in entry_conditions + exit_conditions:
            bt._condition_series(df, cond, cache)
            bt._condition_value(cond)
        date_to_idx = {ts: idx for idx, ts in enumerate(dates)}
        per_sym[sym] = {"df": df, "dates": dates, "bars": df.to_dict("records"), "idx": date_to_idx, "cache": cache}
        all_dates.update(dates.tolist())

    timeline = sorted(all_dates)
    if start is not None:
        start_ts = pd.Timestamp(start)
        eval_dates = [d for d in timeline if d >= start_ts]
    else:
        eval_dates = timeline[1:] if len(timeline) > 1 else timeline
    if not eval_dates:
        raise ValueError("start must be a valid date within the backtest data")

    cash = capital
    total_contributed = capital
    contributions = []
    holdings: dict[str, dict] = {}  # sym -> {shares, cost, buy_date, buy_price, peak_close}
    last_close: dict[str, float] = {}
    pending_exits: dict[str, tuple[str, str]] = {}  # sym -> (reason, signal_date)
    trades = []
    equity_curve = []
    twr_curve = []
    commission_paid = 0.0
    stamp_tax_paid = 0.0
    blocked_orders = 0
    trade_id = 0

    last_dca_bucket = None
    last_rebal_bucket = None
    target_symbols = [sym for sym in symbols if cfg["weights"].get(sym, 0.0) > 0]
    custom = cfg["weighting"] == "custom"
    warnings = []
    if signal_mode:
        for sym in target_symbols:
            info = per_sym[sym]
            first = int(info["dates"].searchsorted(eval_dates[0]))
            signal_idx = first if execution == "same_close" else max(0, first - 1)
            if first < len(info["df"]):
                for warning in bt._entry_warmup_warnings(info["df"], entry_conditions, signal_idx, info["cache"]):
                    warnings.append(f"{sym}: {warning}")
    initially_allocated: set[str] = set()
    has_explicit_exits = bool(
        stop_loss is not None or take_profit is not None or trailing_stop is not None or exit_conditions
    )
    exited_alloc: set[str] = set()
    pending_dca: dict[str, float] = {}

    # Time-weighted return (TWR) tracks pure investment return strictly excluding external cash inflows
    twr_factor = 1.0
    prev_equity = capital

    def is_tradable(row: dict, side: str) -> bool:
        if "volume" in row and (not pd.notna(row["volume"]) or row["volume"] <= 0):
            return False
        limit = row.get("limit_up" if side == "buy" else "limit_down")
        return not (
            limit is not None
            and pd.notna(limit)
            and row.get("high") == row.get("low")
            and abs(float(row["high"]) - float(limit)) < 0.005
        )

    def fill_px(row: dict) -> float:
        return float(row["close"] if execution == "same_close" else row["open"])

    def sell_shares(sym: str, shares_to_sell: int, row: dict, date_str: str, reason: str):
        nonlocal cash, commission_paid, stamp_tax_paid, trade_id
        h = holdings.get(sym)
        if not h or shares_to_sell <= 0:
            return
        qty = min(shares_to_sell, h["shares"])
        if qty <= 0:
            return
        sell_price = fill_px(row) * (1 - slippage)
        gross = qty * sell_price
        proceeds = gross * (1 - commission - stamp_tax)
        commission_paid += gross * commission
        stamp_tax_paid += gross * stamp_tax
        cash += proceeds
        cost_portion = h["cost"] * (qty / h["shares"])
        pnl = proceeds - cost_portion
        days = 0
        with contextlib.suppress(ValueError):
            days = (datetime.strptime(date_str, "%Y-%m-%d") - datetime.strptime(h["buy_date"], "%Y-%m-%d")).days
        trade_id += 1
        trades.append(
            {
                "id": trade_id,
                "symbol": sym,
                "type": "sell",
                "date": date_str,
                "price": round(sell_price, 2),
                "shares": qty,
                "amount": round(proceeds, 2),
                "reason": reason,
                "pnl": round(pnl, 2),
                "pnl_pct": round(pnl / cost_portion, 4) if cost_portion > 0 else 0.0,
                "holding_days": days,
            }
        )
        h["shares"] -= qty
        h["cost"] -= cost_portion
        if h["shares"] <= 0:
            del holdings[sym]

    def portfolio_value(prices: dict[str, float]) -> float:
        return cash + sum(h["shares"] * prices.get(s, h["buy_price"]) for s, h in holdings.items())

    def buy_amount(sym: str, budget: float, row: dict, date_str: str, reason: str) -> bool:
        nonlocal cash, commission_paid, trade_id
        if budget <= 0 or cash <= 0:
            return False
        spend = min(budget, cash)
        buy_price = fill_px(row) * (1 + slippage)
        shares = int(spend / (buy_price * (1 + commission)) / lot_size) * lot_size
        if shares <= 0:
            return False
        cost = shares * buy_price * (1 + commission)
        commission_paid += shares * buy_price * commission
        cash -= cost
        trade_id += 1
        if sym in holdings:
            h = holdings[sym]
            new_shares = h["shares"] + shares
            h["cost"] += cost
            h["shares"] = new_shares
            h["buy_price"] = round(h["cost"] / new_shares, 4)
            h["peak_close"] = max(h["peak_close"], float(row["close"]))
        else:
            holdings[sym] = {
                "shares": shares,
                "cost": cost,
                "buy_date": date_str,
                "buy_price": round(buy_price, 4),
                "peak_close": float(row["close"]),
            }
        trades.append(
            {
                "id": trade_id,
                "symbol": sym,
                "type": "buy",
                "date": date_str,
                "price": round(buy_price, 2),
                "shares": shares,
                "amount": round(cost, 2),
                "reason": reason,
            }
        )
        return True

    def process_exits(ts, date_str: str) -> set[str]:
        nonlocal blocked_orders
        sold: set[str] = set()
        for sym in list(holdings.keys()):
            info = per_sym[sym]
            idx = info["idx"].get(ts)
            if idx is None:
                continue
            sig_idx = idx if execution == "same_close" else idx - 1
            if sig_idx < 0:
                continue
            row = info["bars"][idx]
            sig_price = float(info["bars"][sig_idx]["close"])
            sig_date = str(info["dates"].iloc[sig_idx].date())
            h = holdings[sym]
            h["peak_close"] = max(h["peak_close"], sig_price)
            pnl_pct = (sig_price - h["buy_price"]) / h["buy_price"]
            sell, reason = False, ""
            if stop_loss is not None and pnl_pct <= stop_loss:
                sell, reason = True, f"止损触发 ({round(pnl_pct * 100, 1)}% <= {round(stop_loss * 100, 1)}%)"
            elif trailing_stop is not None and sig_price <= h["peak_close"] * (1 - trailing_stop):
                dd = (h["peak_close"] - sig_price) / h["peak_close"]
                sell, reason = (
                    True,
                    f"移动止损触发 (较高点回撤 {round(dd * 100, 1)}% >= {round(trailing_stop * 100, 1)}%)",
                )
            elif take_profit is not None and pnl_pct >= take_profit:
                sell, reason = True, f"止盈触发 ({round(pnl_pct * 100, 1)}% >= {round(take_profit * 100, 1)}%)"
            elif exit_conditions:
                sell, reason = bt.evaluate_conditions(info["df"], exit_conditions, exit_logic, sig_idx, info["cache"])

            if sym in pending_exits:
                sell, reason, sig_date = True, pending_exits[sym][0], pending_exits[sym][1]

            if sell:
                if not is_tradable(row, "sell"):
                    pending_exits[sym] = (reason, sig_date)
                    blocked_orders += 1
                else:
                    pending_exits.pop(sym, None)
                    sell_shares(sym, h["shares"], row, date_str, reason)
                    sold.add(sym)
        return sold

    for ts in eval_dates:
        date_str = str(ts.date())
        # Refresh last known closes for symbols that have a bar prior to ts
        for sym in symbols:
            info = per_sym[sym]
            idx = info["idx"].get(ts)
            if idx is not None and idx > 0 and sym not in last_close:
                last_close[sym] = float(info["bars"][idx - 1]["close"])

        # Determine valuation prices at contribution/execution time for exact TWR sub-period linking
        exec_prices: dict[str, float] = {}
        for sym in symbols:
            info = per_sym[sym]
            idx = info["idx"].get(ts)
            if idx is not None:
                exec_prices[sym] = fill_px(info["bars"][idx])
            elif sym in last_close:
                exec_prices[sym] = last_close[sym]

        # Step 1: Scheduled DCA contribution (links pre-deposit return before adding fresh cash)
        dca_added = 0.0
        if cfg["dca"] is not None:
            bucket = _schedule_bucket(ts, cfg["dca"]["frequency"])
            if last_dca_bucket is None:
                last_dca_bucket = bucket
            elif bucket != last_dca_bucket:
                last_dca_bucket = bucket
                dca_added = cfg["dca"]["amount"]

        pre_deposit_equity = None
        if dca_added > 0:
            pre_deposit_equity = portfolio_value(exec_prices)
            if prev_equity > 0:
                twr_factor *= pre_deposit_equity / prev_equity
            cash += dca_added
            total_contributed += dca_added
            contributions.append({"date": date_str, "amount": round(dca_added, 2)})

        # Step 2: Execute either signal-driven multi-position mode or target-allocation/rebalance mode
        if signal_mode:
            sold_today = process_exits(ts, date_str)

            # Entries for non-held symbols (excluding symbols sold on this same bar) up to max_positions
            if custom:
                entry_equity = portfolio_value(exec_prices)
            for sym in target_symbols:
                remaining_slots = cfg["max_positions"] - len(holdings)
                if remaining_slots <= 0 or cash <= 0:
                    break
                if sym in holdings or sym in sold_today:
                    continue
                info = per_sym[sym]
                idx = info["idx"].get(ts)
                if idx is None:
                    continue
                sig_idx = idx if execution == "same_close" else idx - 1
                if sig_idx < 0:
                    continue
                hit, reason = bt.evaluate_conditions(info["df"], entry_conditions, entry_logic, sig_idx, info["cache"])
                if not hit:
                    continue
                row = info["bars"][idx]
                if not is_tradable(row, "buy"):
                    blocked_orders += 1
                    continue
                if custom:
                    budget = entry_equity * cfg["weights"][sym] * cfg["size"]
                else:
                    budget = cash * cfg["size"] / remaining_slots
                buy_amount(sym, budget, row, date_str, reason)
        else:
            # Allocation / Rebalance / DCA mode
            if has_explicit_exits or pending_exits:
                sold_today = process_exits(ts, date_str)
                for sym in sold_today | set(pending_exits.keys()):
                    exited_alloc.add(sym)
                    initially_allocated.add(sym)
                    pending_dca.pop(sym, None)

            rebal_due = False
            if cfg["rebalance"] != "none":
                bucket = _schedule_bucket(ts, cfg["rebalance"])
                if last_rebal_bucket is None:
                    last_rebal_bucket = bucket
                elif bucket != last_rebal_bucket:
                    last_rebal_bucket = bucket
                    rebal_due = True

            port_value = portfolio_value(exec_prices)
            rebalanced_today = False

            # First: complete initial allocation for any target-weight symbol not yet deployed (handles staggered start dates)
            pending_initial = [
                sym for sym in target_symbols if sym not in initially_allocated and sym not in exited_alloc
            ]
            if pending_initial and not rebal_due:
                unalloc_weight = sum(cfg["weights"][s] for s in pending_initial)
                reserved_dca = sum(pending_dca.values()) + (dca_added if dca_added > 0 else 0.0)
                avail_cash_for_init = max(0.0, cash - reserved_dca)
                for sym in pending_initial:
                    info = per_sym[sym]
                    idx = info["idx"].get(ts)
                    if idx is None:
                        continue
                    row = info["bars"][idx]
                    if not is_tradable(row, "buy"):
                        blocked_orders += 1
                        continue
                    share_of_unalloc = cfg["weights"][sym] / unalloc_weight if unalloc_weight > 0 else 0.0
                    budget = min(avail_cash_for_init * share_of_unalloc, port_value * cfg["weights"][sym])
                    if buy_amount(sym, budget, row, date_str, "初始建仓"):
                        initially_allocated.add(sym)
                        avail_cash_for_init = max(0.0, avail_cash_for_init - budget)
                        unalloc_weight = max(0.0, unalloc_weight - cfg["weights"][sym])
                # Recompute port_value after initial buys
                port_value = portfolio_value(exec_prices)

            # Credit scheduled DCA budgets per active symbol before rebalance/deployment so suspended bars retain them
            if dca_added > 0:
                for sym in target_symbols:
                    if sym in exited_alloc or sym in pending_exits:
                        continue
                    pending_dca[sym] = pending_dca.get(sym, 0.0) + dca_added * cfg["weights"][sym]

            if rebal_due and port_value > 0:
                if cfg["drift_threshold"] is None:
                    do_rebalance = True
                else:
                    max_drift = (
                        max(
                            abs(
                                (holdings.get(s, {}).get("shares", 0) * exec_prices.get(s, 0.0) / port_value)
                                - cfg["weights"][s]
                            )
                            for s in symbols
                            if s not in exited_alloc
                        )
                        if any(s not in exited_alloc for s in symbols)
                        else 0.0
                    )
                    do_rebalance = max_drift >= cfg["drift_threshold"]

                if do_rebalance:
                    reason = f"定期再平衡 ({cfg['rebalance']})"
                    # Clear pending DCA for any symbol already at/above target using carried valuation,
                    # even when its bar is missing on the rebalance date.
                    blocked_underweight_syms: set[str] = set()
                    for sym in symbols:
                        if sym in exited_alloc or sym in pending_exits:
                            continue
                        px = exec_prices.get(sym, holdings.get(sym, {}).get("buy_price", 0.0))
                        target_val = port_value * cfg["weights"][sym]
                        cur_val = holdings.get(sym, {}).get("shares", 0) * px
                        if cur_val >= target_val:
                            pending_dca.pop(sym, None)
                        else:
                            info = per_sym[sym]
                            idx = info["idx"].get(ts)
                            if idx is None or not is_tradable(info["bars"][idx], "buy"):
                                blocked_underweight_syms.add(sym)

                    # Sell overweight positions first
                    for sym in symbols:
                        if sym in exited_alloc or sym in pending_exits:
                            continue
                        info = per_sym[sym]
                        idx = info["idx"].get(ts)
                        if idx is None or sym not in holdings:
                            continue
                        row = info["bars"][idx]
                        px = exec_prices[sym]
                        target_val = port_value * cfg["weights"][sym]
                        cur_val = holdings[sym]["shares"] * px
                        if cur_val > target_val:
                            excess_shares = int((cur_val - target_val) / px / lot_size) * lot_size
                            if excess_shares > 0:
                                if not is_tradable(row, "sell"):
                                    blocked_orders += 1
                                else:
                                    sell_shares(sym, excess_shares, row, date_str, reason)

                    # Reserve cash for blocked underweight symbols' pending DCA so tradable buys don't exhaust it
                    reserved_blocked_dca = sum(pending_dca.get(s, 0.0) for s in blocked_underweight_syms)

                    # Buy underweight positions; only clear pending DCA when actually filled
                    for sym in symbols:
                        if sym in exited_alloc or sym in pending_exits:
                            continue
                        info = per_sym[sym]
                        idx = info["idx"].get(ts)
                        if idx is None:
                            continue
                        row = info["bars"][idx]
                        px = exec_prices[sym]
                        target_val = port_value * cfg["weights"][sym]
                        cur_val = holdings.get(sym, {}).get("shares", 0) * px
                        deficit = target_val - cur_val
                        if deficit > 0:
                            if not is_tradable(row, "buy"):
                                blocked_orders += 1
                            else:
                                avail_cash = max(0.0, cash - reserved_blocked_dca)
                                buy_budget = min(deficit, avail_cash)
                                if buy_amount(sym, buy_budget, row, date_str, reason):
                                    initially_allocated.add(sym)
                                    pending_dca.pop(sym, None)
                    rebalanced_today = True

            # Deploy fresh & retained blocked DCA budgets whenever rebalance did not run on this bar
            if not rebalanced_today:
                for sym in list(pending_dca.keys()):
                    if sym in exited_alloc or sym in pending_exits:
                        pending_dca.pop(sym, None)
                        continue
                    budget = pending_dca[sym]
                    if budget <= 0:
                        pending_dca.pop(sym, None)
                        continue
                    info = per_sym[sym]
                    idx = info["idx"].get(ts)
                    if idx is None:
                        continue
                    row = info["bars"][idx]
                    if not is_tradable(row, "buy"):
                        blocked_orders += 1
                        continue
                    if buy_amount(sym, budget, row, date_str, f"定期定投 ({cfg['dca']['frequency']})"):
                        pending_dca.pop(sym, None)

        # Step 3: Mark-to-market at close & link TWR sub-period
        for sym in symbols:
            info = per_sym[sym]
            idx = info["idx"].get(ts)
            if idx is not None:
                last_close[sym] = float(info["bars"][idx]["close"])
        equity = portfolio_value(last_close)
        if dca_added > 0 and pre_deposit_equity is not None:
            post_deposit_base = pre_deposit_equity + dca_added
            if post_deposit_base > 0:
                twr_factor *= equity / post_deposit_base
        elif prev_equity > 0:
            twr_factor *= equity / prev_equity
        prev_equity = equity
        equity_curve.append({"date": date_str, "equity": round(equity, 2)})
        twr_curve.append({"date": date_str, "equity": round(capital * twr_factor, 2)})

    final_equity = equity_curve[-1]["equity"] if equity_curve else capital
    final_holdings = []
    for sym, h in holdings.items():
        px = last_close.get(sym, h["buy_price"])
        mv = round(h["shares"] * px, 2)
        final_holdings.append(
            {
                "symbol": sym,
                "shares": h["shares"],
                "close": round(px, 4),
                "price_date": per_sym[sym]["dates"].iloc[-1].date().isoformat(),
                "market_value": mv,
                "weight": round(mv / final_equity, 4) if final_equity > 0 else 0.0,
            }
        )

    out = {
        "warnings": warnings,
        "mode": "portfolio_signal" if signal_mode else "portfolio_allocation",
        "symbols": symbols,
        "market": market,
        "currency": currency,
        "trades": trades,
        "equity_curve": equity_curve,
        "twr_curve": twr_curve,
        "final_equity": final_equity,
        "final_cash": round(cash, 2),
        "final_holdings": final_holdings,
        "total_contributed": round(total_contributed, 2),
        "time_weighted_return": round(twr_factor - 1.0, 4),
        "contributions": {
            "count": len(contributions),
            "total_added": round(total_contributed - capital, 2),
            "schedule": contributions,
        }
        if cfg["dca"] is not None
        else None,
        "portfolio": {
            "rebalance": cfg["rebalance"],
            "weighting": cfg["weighting"],
            "weights": {k: round(v, 4) for k, v in cfg["weights"].items()},
            "max_positions": cfg["max_positions"],
        },
        "execution": {
            "model": execution,
            "blocked_orders": blocked_orders,
            "unfilled_order": bool(pending_exits or pending_dca),
            "limitations": [
                "Stops are close signals, not intraday guaranteed stop prices",
                "Historical price limits are enforced only when limit_up/limit_down are supplied",
                "Queue priority, partial fills, market impact and settlement are not simulated",
                "Adjusted OHLC are synthetic prices; corporate actions and cash dividends are not simulated separately",
            ],
        },
        "costs": {
            "slippage": slippage,
            "commission": commission,
            "stamp_tax": stamp_tax,
            "commission_paid": round(commission_paid, 2),
            "stamp_tax_paid": round(stamp_tax_paid, 2),
        },
    }
    return out
