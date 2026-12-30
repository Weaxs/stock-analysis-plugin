#!/usr/bin/env python3
"""Signal tracker — record/evaluate/summary for AI trade suggestions.

The single stateful exception in an otherwise stateless toolset: a small JSONL
store lets the host agent track the after-the-fact performance of the buy/sell
suggestions it issues. Store path: $STOCK_SIGNAL_STORE, else
~/.stock-analysis/signals.jsonl (pathlib.Path.home(), cross-platform). Every
subcommand accepts --store PATH to override (tests point it at tmp_path). The
host decides when to record and when to evaluate.
"""

import argparse
import contextlib
import json
import math
import os
import sys
import time
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from uuid import uuid4
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _cache import atomic_write, file_lock
from _inproc import run_tool_fast as run_tool  # noqa: E402
from _stock_codes import detect_market  # noqa: E402
from _subproc import command_timeout, error_message, utf8_stdio  # noqa: E402

_MARKET_TIMEZONES = {
    "A": "Asia/Shanghai",
    "HK": "Asia/Hong_Kong",
    "US": "America/New_York",
    "JP": "Asia/Tokyo",
    "KR": "Asia/Seoul",
    "TW": "Asia/Taipei",
}


def _price_date(value, market):
    if not isinstance(value, str) or not value:
        return None
    try:
        if len(value) == 10:
            return datetime.strptime(value, "%Y-%m-%d").date().isoformat()
        timestamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if timestamp.tzinfo is None:
            return None
        return timestamp.astimezone(ZoneInfo(_MARKET_TIMEZONES[market])).date().isoformat()
    except (ValueError, KeyError, OverflowError):
        return None


def _default_store() -> Path:
    env = os.environ.get("STOCK_SIGNAL_STORE")
    return Path(env) if env else Path.home() / ".stock-analysis" / "signals.jsonl"


def _store_path(args) -> Path:
    return Path(args.store) if args.store else _default_store()


def _validate_signal(record):
    if not isinstance(record, dict) or any(
        not isinstance(record.get(field), str) or not record[field] for field in ("id", "symbol", "record_date")
    ):
        raise ValueError("Invalid signal identity/date")
    if record.get("status") not in ("open", "closed") or record.get("direction") not in ("buy", "sell"):
        raise ValueError("Invalid signal status/direction")
    if record.get("source") is not None and not isinstance(record["source"], str):
        raise ValueError("Signal source must be a string")
    if record.get("entry_price") is None or any(
        isinstance(record.get(field), bool)
        or not isinstance(record[field], (int, float))
        or not math.isfinite(record[field])
        or record[field] <= 0
        for field in ("entry_price", "target_price", "stop_price")
        if record.get(field) is not None
    ):
        raise ValueError("Signal prices must be finite and positive")
    entry = record["entry_price"]
    target = record.get("target_price")
    stop = record.get("stop_price")
    if record["direction"] == "buy":
        valid_prices = (target is None or target > entry) and (stop is None or stop < entry)
    else:
        valid_prices = (target is None or target < entry) and (stop is None or stop > entry)
    if not valid_prices:
        raise ValueError("Signal target/stop prices conflict with direction")
    horizon = record.get("horizon_days")
    if isinstance(horizon, bool) or not isinstance(horizon, int) or horizon <= 0:
        raise ValueError("Signal horizon_days must be a positive integer")
    try:
        date = datetime.strptime(record["record_date"], "%Y-%m-%d")
    except ValueError as e:
        raise ValueError("Signal date must be YYYY-MM-DD") from e
    if date.strftime("%Y-%m-%d") != record["record_date"]:
        raise ValueError("Signal date must be YYYY-MM-DD")


@contextlib.contextmanager
def _store_lock(store: Path):
    # Replacing the JSONL must not replace the lock inode.
    with file_lock(store.with_name(store.name + ".lock")):
        yield


def _load_records(store: Path, strict: bool = False) -> list:
    if not store.exists():
        return []
    records = []
    for number, line in enumerate(store.read_text(encoding="utf-8").splitlines(), 1):
        line = line.strip()
        if line:
            try:
                record = json.loads(line)
            except json.JSONDecodeError as e:
                if strict:
                    raise ValueError(f"Invalid signal JSON at line {number}; store left unchanged") from e
                continue
            if strict:
                try:
                    _validate_signal(record)
                except ValueError as e:
                    raise ValueError(f"Invalid signal record at line {number}; store left unchanged: {e}") from e
            records.append(record)
    return records


def _save_records(store: Path, records: list):
    """Atomic rewrite; caller holds the store lock."""
    with atomic_write(store) as stream:
        stream.write("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in records))


def _append_record(store: Path, record: dict):
    """Append one complete JSON line; caller holds the store lock."""
    payload = (json.dumps(record, ensure_ascii=False, default=str, allow_nan=False) + "\n").encode("utf-8")
    previous = store.read_bytes() if store.exists() else b""
    # Publish only complete records; a failed append must not leave a corrupt tail.
    with atomic_write(store, binary=True) as stream:
        stream.write(previous)
        if previous and not previous.endswith(b"\n"):
            stream.write(b"\n")
        stream.write(payload)


def cmd_record(args):
    entry_price = args.entry_price
    price_as_of = None
    if entry_price is None:
        quote = run_tool("stock_data.py", ["quote", args.symbol])
        if not isinstance(quote, dict) or "error" in quote or quote.get("price") is None:
            return {"error": f"cannot determine entry price for {args.symbol}: quote unavailable"}
        entry_price = quote["price"]
        price_as_of = quote.get("data_as_of") if isinstance(quote.get("data_as_of"), str) else None
    market = detect_market(args.symbol)
    date = args.date or datetime.now(ZoneInfo(_MARKET_TIMEZONES[market])).date().isoformat()
    price_date = _price_date(price_as_of, market) if price_as_of else None
    record = {
        "id": f"{date}-{args.symbol}-{uuid4().hex[:8]}",
        "symbol": args.symbol,
        "market": market,
        "direction": args.direction,
        "entry_price": entry_price,
        "target_price": args.target_price,
        "stop_price": args.stop_price,
        "horizon_days": args.horizon_days,
        "source": args.source,
        "note": args.note,
        "record_date": date,
        "price_as_of": price_as_of,
        "price_date": price_date,
        "status": "open",
        "outcome": None,
    }
    store = _store_path(args)
    try:
        _validate_signal(record)
        if price_date and price_date > date:
            raise ValueError("price_as_of cannot be later than record_date; use an explicit historical entry price")
        with _store_lock(store):
            _load_records(store, strict=True)
            _append_record(store, record)
    except (OSError, ValueError) as e:
        return {"error": error_message(e)}
    return record


def _evaluate_bars(rec: dict, bars: list):
    """Judge one open record against daily bars after record_date.

    Returns (outcome, exit_price, exit_date), or None when the record stays open
    (fewer post-record bars than horizon_days and nothing triggered). Opening
    stops fill at the open and opening targets at the target. Otherwise stop is
    checked before target within each bar."""
    entry = rec.get("entry_price")
    if not isinstance(entry, (int, float)) or entry <= 0:
        return None
    direction = rec.get("direction")
    target = rec.get("target_price")
    stop = rec.get("stop_price")
    horizon = rec.get("horizon_days") or 10
    eligible = sorted(
        (b for b in bars if str(b.get("date", "")) > str(rec.get("record_date", ""))),
        key=lambda b: str(b.get("date", "")),
    )
    for i, bar in enumerate(eligible, 1):
        opening, high, low, close = (bar.get(key) for key in ("open", "high", "low", "close"))
        if direction == "buy":
            hit_opening_stop = stop is not None and opening is not None and opening <= stop
            hit_opening_target = target is not None and opening is not None and opening >= target
            hit_stop = stop is not None and low is not None and low <= stop
            hit_target = target is not None and high is not None and high >= target
        else:
            hit_opening_stop = stop is not None and opening is not None and opening >= stop
            hit_opening_target = target is not None and opening is not None and opening <= target
            hit_stop = stop is not None and high is not None and high >= stop
            hit_target = target is not None and low is not None and low <= target
        if hit_opening_stop:
            return "stop_hit", opening, bar.get("date")
        if hit_opening_target:
            return "target_hit", target, bar.get("date")
        if hit_stop:
            return "stop_hit", stop, bar.get("date")
        if hit_target:
            return "target_hit", target, bar.get("date")
        if i >= horizon:
            if not isinstance(close, (int, float)):
                return None
            ret = (close - entry) / entry * 100 * (1 if direction == "buy" else -1)
            outcome = "timeout_flat" if ret == 0 else "timeout_profit" if ret > 0 else "timeout_loss"
            return outcome, close, bar.get("date")
    return None


def _kline_count(rec: dict) -> int:
    """Daily bars to fetch for evaluation: horizon + buffer, but at least enough to
    reach back to record_date (calendar days >= trading days), capped at 800."""
    horizon = rec.get("horizon_days") or 10
    try:
        elapsed = (datetime.now() - datetime.strptime(str(rec.get("record_date", "")), "%Y-%m-%d")).days
    except ValueError:
        elapsed = 0
    return min(max(horizon + 40, elapsed + 15), 800)


def _valid_bar(bar, require_open=True) -> bool:
    if not isinstance(bar, dict):
        return False
    try:
        date = datetime.strptime(bar["date"], "%Y-%m-%d")
    except (KeyError, TypeError, ValueError):
        return False
    keys = ("open", "high", "low", "close") if require_open or bar.get("open") is not None else ("high", "low", "close")
    if date.strftime("%Y-%m-%d") != bar["date"] or not all(
        not isinstance(bar.get(key), bool)
        and isinstance(bar.get(key), (int, float))
        and math.isfinite(bar[key])
        and bar[key] > 0
        for key in keys
    ):
        return False
    return all(bar["low"] <= bar[key] <= bar["high"] for key in ("open", "close") if bar.get(key) is not None)


def _verify_no_corporate_action(rec: dict, bars: list, anchor_idx: int, has_price_date: bool, remaining: float) -> bool:
    """Verify via complete dividend+split history and exact anchor-bar price match that no
    ex-dividend or split invalidated the 1:1 price correspondence between entry_price and adjusted bars."""
    anchor = bars[anchor_idx]
    entry = rec.get("entry_price")
    low = anchor.get("low")
    high = anchor.get("high")
    if not (
        isinstance(entry, (int, float))
        and isinstance(low, (int, float))
        and isinstance(high, (int, float))
        and low - 1e-6 <= entry <= high + 1e-6
    ):
        return False

    anchor_date = anchor["date"]
    last_date = max(bar["date"] for bar in bars)
    try:
        anchor_dt = datetime.strptime(anchor_date, "%Y-%m-%d").date()
        last_dt = datetime.strptime(last_date, "%Y-%m-%d").date()
        ref_today = max(datetime.now().date(), last_dt)
    except ValueError:
        return False

    years_needed = max(2, math.ceil((ref_today - anchor_dt).days / 365.25) + 1)
    if years_needed > 20:
        return False

    # Omit --market (only supported for ranking A/HK) and pass --no-cache so cached histories cannot miss a new ex-date.
    div_data = run_tool(
        "value_data.py",
        ["dividends", "--symbol", rec["symbol"], "--mode", "history", "--years", str(years_needed), "--no-cache"],
        timeout=min(30, max(remaining, 1)),
    )
    if not isinstance(div_data, dict) or "error" in div_data or not isinstance(div_data.get("history"), list):
        return False
    if not div_data.get("source"):
        return False
    # Require fresh, non-cached corporate-action history and complete verified action coverage.
    if div_data.get("cache_bypassed") is not True:
        return False
    if (
        not div_data["history"]
        or div_data.get("splits_checked") is not True
        or div_data.get("capital_gains_checked") is not True
        or div_data.get("corporate_actions_complete") is not True
    ):
        return False
    warnings = [str(w).lower() for w in (div_data.get("warnings") or [])]
    blocked_markers = (
        "missing/invalid",
        "unavailable",
        "no dividend history",
        "absence is not interpreted as zero",
    )
    if any(any(marker in w for marker in blocked_markers) for w in warnings):
        return False

    # Verify fresh history coverage spans anchor_date..last_date (never trust request-time `as_of`).
    years_returned = div_data.get("history_years_requested")
    current_through_raw = div_data.get("history_current_through")
    covered_from_raw = div_data.get("history_covered_from")
    if (
        isinstance(years_returned, bool)
        or not isinstance(years_returned, (int, float))
        or years_returned < years_needed
    ):
        return False
    if isinstance(current_through_raw, str) and len(current_through_raw) >= 10:
        try:
            current_through_dt = datetime.strptime(current_through_raw[:10], "%Y-%m-%d").date()
        except ValueError:
            return False
        if current_through_dt < last_dt:
            return False
        # Verify anchor_date is strictly after the producer's cutoff (current_through - 365.25 * years_returned).
        if (current_through_dt - anchor_dt).days >= int(365.25 * years_returned):
            return False
    else:
        return False
    if covered_from_raw is not None:
        if not isinstance(covered_from_raw, str) or len(covered_from_raw) < 10:
            return False
        try:
            covered_from_dt = datetime.strptime(covered_from_raw[:10], "%Y-%m-%d").date()
        except ValueError:
            return False
        if covered_from_dt > anchor_dt:
            return False

    # Require at least one past/paid event (not only future calendar rows) so history confirms actual coverage.
    events = list(div_data.get("history") or []) + list(div_data.get("calendar") or [])
    has_past_event = False
    for ev in events:
        if not isinstance(ev, dict):
            return False
        status = str(ev.get("status") or "")
        ex_date = ev.get("ex_date")
        if status in ("实施分配", "paid") and not ex_date:
            return False
        if not isinstance(ex_date, str) or len(ex_date) < 10:
            continue
        ex_day = ex_date[:10]
        if ex_day <= last_date:
            has_past_event = True
        if anchor_date < ex_day <= last_date:
            return False
        if not has_price_date and ex_day == anchor_date:
            return False

    for action_key in ("splits", "capital_gains"):
        action_rows = div_data.get(action_key)
        if action_rows is not None:
            if not isinstance(action_rows, list):
                return False
            for act in action_rows:
                if not isinstance(act, dict):
                    return False
                ex_date = act.get("ex_date")
                if not isinstance(ex_date, str) or len(ex_date) < 10:
                    return False
                ex_day = ex_date[:10]
                if anchor_date < ex_day <= last_date:
                    return False
                if not has_price_date and ex_day == anchor_date:
                    return False

    return has_past_event


def _price_factor(rec, bars, *, remaining: float | None = None):
    market = rec.get("market") or detect_market(rec["symbol"])
    price_date = _price_date(rec.get("price_date") or rec.get("price_as_of"), market)
    if price_date and price_date > rec["record_date"]:
        return None, None
    if all(bar.get("adjusted") == "none" for bar in bars):
        return 1.0, "unadjusted"
    anchor_date = price_date or rec["record_date"]
    has_price_date = price_date is not None
    anchor_idx = next((i for i, bar in enumerate(bars) if bar["date"] == anchor_date), None)
    if anchor_idx is None:
        anchor_idx = next((i for i in range(len(bars) - 1, -1, -1) if bars[i]["date"] <= anchor_date), None)
        if anchor_idx is None:
            return None, None
        next_bar = next((bar for bar in bars if bar["date"] > anchor_date), None)
        if (
            not has_price_date
            and next_bar is not None
            and next_bar.get("adjustment_factor") != bars[anchor_idx].get("adjustment_factor")
        ):
            return None, None
    elif (
        anchor_idx
        and not has_price_date
        and bars[anchor_idx - 1].get("adjustment_factor") != bars[anchor_idx].get("adjustment_factor")
    ):
        return None, None
    anchor = bars[anchor_idx]
    factor = anchor.get("adjustment_factor")
    basis = anchor.get("adjusted")
    if basis in ("qfq", "total_return") and all(bar.get("adjusted") == basis for bar in bars):
        if not isinstance(factor, bool) and isinstance(factor, (int, float)) and math.isfinite(factor) and factor > 0:
            return factor, "adjustment_factor"
        if remaining is not None and _verify_no_corporate_action(rec, bars, anchor_idx, has_price_date, remaining):
            return 1.0, "no_corporate_action_verified"
    return None, None


def cmd_evaluate(args):
    deadline = time.monotonic() + command_timeout("signal_tracker.py", ["evaluate"]) - 30
    store = _store_path(args)
    try:
        with _store_lock(store):
            records = _load_records(store, strict=True)
    except (OSError, ValueError) as e:
        return {"error": error_message(e)}
    results = []
    evaluated = closed = 0
    changed = False
    deferred = 0
    # Compute the max bar count needed per symbol so repeated open signals for the same symbol share one kline fetch.
    max_count_by_symbol: dict[str, int] = {}
    need_by_record: dict[int, int] = {}
    for rec in records:
        if rec.get("status") == "open" and (not args.symbol or rec.get("symbol") == args.symbol):
            sym = rec["symbol"]
            need = _kline_count(rec)
            need_by_record[id(rec)] = need
            max_count_by_symbol[sym] = max(max_count_by_symbol.get(sym, 0), need)
    cached_bars: dict[str, list] = {}
    for rec in records:
        if rec.get("status") != "open":
            continue
        if args.symbol and rec.get("symbol") != args.symbol:
            continue
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            deferred += 1
            continue
        evaluated += 1
        sym = rec["symbol"]
        entry = {"id": rec.get("id"), "symbol": sym}
        if sym in cached_bars:
            raw_bars = cached_bars[sym]
        else:
            raw_bars = run_tool(
                "stock_data.py",
                ["kline", sym, "--period", "daily", "--count", str(max_count_by_symbol[sym])],
                timeout=min(command_timeout("stock_data.py", ["kline"]), remaining),
            )
            if isinstance(raw_bars, list) and raw_bars:
                cached_bars[sym] = raw_bars
        # Slice back to each signal's own history window so invalid bars outside its window cannot disqualify it.
        need = need_by_record[id(rec)]
        bars = raw_bars[-need:] if isinstance(raw_bars, list) and need > 0 else raw_bars
        if (
            not isinstance(bars, list)
            or not bars
            or any(not _valid_bar(bar, require_open=rec.get("stop_price") is not None) for bar in bars)
            or len({bar["date"] for bar in bars}) != len(bars)
            or min(str(b.get("date", ""))[:10] for b in bars) > rec["record_date"]
        ):
            entry.update({"outcome": "skipped_no_data", "return_pct": None, "exit_date": None})
        else:
            factor, verification = _price_factor(rec, bars, remaining=max(deadline - time.monotonic(), 0))
            if factor is None:
                entry.update(
                    outcome="skipped_price_basis",
                    return_pct=None,
                    exit_date=None,
                    warning="Adjusted or unknown prices lack a verified conversion to the original signal prices",
                )
            else:
                decimal_factor = Decimal(str(factor))
                priced = dict(rec)
                for key in ("entry_price", "target_price", "stop_price"):
                    if priced.get(key) is not None:
                        priced[key] = float(Decimal(str(priced[key])) * decimal_factor)
                ev = _evaluate_bars(priced, bars)
                if ev is None:
                    entry.update({"outcome": "open", "return_pct": None, "exit_date": None})
                else:
                    outcome, exit_price, exit_date = ev
                    exit_price = float(Decimal(str(exit_price)) / decimal_factor)
                    ret = round((exit_price - rec["entry_price"]) / rec["entry_price"] * 100, 2)
                    if rec.get("direction") == "sell":
                        ret = -ret
                    basis_info = {"adjusted": bars[0].get("adjusted"), "factor": factor}
                    if verification == "no_corporate_action_verified":
                        basis_info["verification"] = verification
                    rec.update(
                        {
                            "status": "closed",
                            "outcome": outcome,
                            "exit_price": exit_price,
                            "exit_date": exit_date,
                            "return_pct": ret,
                            "evaluation_price_basis": basis_info,
                        }
                    )
                    changed = True
                    entry.update({"outcome": outcome, "return_pct": ret, "exit_date": exit_date})
        results.append(entry)
    if results:
        try:
            updates = {r["id"]: r for r in records if r.get("status") == "closed"}
            with _store_lock(store):
                current = _load_records(store, strict=True)
                merged = [updates.get(r["id"], r) if r.get("status") == "open" else r for r in current]
                if deferred:
                    attempted = {entry["id"] for entry in results}
                    positions = [
                        i
                        for i, rec in enumerate(merged)
                        if rec.get("status") == "open" and (not args.symbol or rec.get("symbol") == args.symbol)
                    ]
                    # Keep closed/unselected records in place; give unattempted signals the next turn.
                    queued = sorted((merged[i] for i in positions), key=lambda rec: rec["id"] in attempted)
                    for i, rec in zip(positions, queued):
                        merged[i] = rec
                if changed or deferred:
                    _save_records(store, merged)
                persisted = {r["id"]: r for r in merged}
                for entry in results:
                    rec = persisted[entry["id"]]
                    if rec.get("status") == "closed":
                        entry.update({key: rec.get(key) for key in ("outcome", "return_pct", "exit_date")})
                        closed += 1
        except (OSError, ValueError) as e:
            return {"error": error_message(e)}
    return {
        "evaluated": evaluated,
        "closed": closed,
        "still_open": evaluated + deferred - closed,
        "results": results,
        "deferred": deferred,
        "complete": deferred == 0,
        "warnings": ["Time budget exhausted; deferred signals remain open for the next evaluation"] if deferred else [],
    }


def cmd_summary(args):
    store = _store_path(args)
    try:
        with _store_lock(store):
            records = _load_records(store, strict=True)
    except (OSError, ValueError) as e:
        return {"error": error_message(e)}
    filtered = records
    if args.source:
        filtered = [r for r in filtered if r.get("source") == args.source]
    if args.symbol:
        filtered = [r for r in filtered if r.get("symbol") == args.symbol]
    if args.status != "all":
        filtered = [r for r in filtered if r.get("status") == args.status]

    closed_recs = [r for r in filtered if r.get("status") == "closed"]
    closed = len(closed_recs)
    counts = {
        o: sum(1 for r in closed_recs if r.get("outcome") == o)
        for o in ("target_hit", "stop_hit", "timeout_profit", "timeout_loss", "timeout_flat")
    }
    wins = counts["target_hit"] + counts["timeout_profit"]
    returns = [
        r["return_pct"]
        for r in closed_recs
        if isinstance(r.get("return_pct"), (int, float))
        and not isinstance(r["return_pct"], bool)
        and math.isfinite(r["return_pct"])
    ]
    by_source = {}
    for r in closed_recs:
        agg = by_source.setdefault(r.get("source") or "unknown", {"closed": 0, "wins": 0, "returns": []})
        agg["closed"] += 1
        value = r.get("return_pct")
        if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
            agg["returns"].append(value)
        if r.get("outcome") in ("target_hit", "timeout_profit"):
            agg["wins"] += 1
    for agg in by_source.values():
        samples = agg.pop("returns")
        agg["return_samples"] = len(samples)
        agg["avg_return_pct"] = round(sum(samples) / len(samples), 2) if samples else None
        agg["sample_warning"] = "Small observational sample; not strategy validation" if len(samples) < 15 else None
        agg["win_rate"] = round(agg["wins"] / agg["closed"] * 100, 2) if agg["closed"] else None
    return {
        "filters": {"source": args.source, "symbol": args.symbol, "status": args.status},
        "summary": {
            "total": len(filtered),
            "open": sum(1 for r in filtered if r.get("status") == "open"),
            "closed": closed,
            **counts,
            "win_rate": round(wins / closed * 100, 2) if closed else None,
            "avg_return_pct": round(sum(returns) / len(returns), 2) if returns else None,
        },
        "by_source": by_source,
        "records": filtered,
    }


def main():
    parser = argparse.ArgumentParser(description="Signal tracker — AI suggestion outcome store (JSONL)")
    sub = parser.add_subparsers(dest="command")

    p_rec = sub.add_parser("record")
    p_rec.add_argument("symbol")
    p_rec.add_argument("--direction", required=True, choices=["buy", "sell"])
    p_rec.add_argument("--entry-price", type=float, default=None, help="Default: current price via stock_data quote")
    p_rec.add_argument("--target-price", type=float, default=None)
    p_rec.add_argument("--stop-price", type=float, default=None)
    p_rec.add_argument("--horizon-days", type=int, default=10)
    p_rec.add_argument("--source", default=None)
    p_rec.add_argument("--note", default=None)
    p_rec.add_argument("--date", default=None, help="Record date YYYY-MM-DD (default: today)")
    p_rec.add_argument("--store", default=None, help="JSONL store path override")

    p_eval = sub.add_parser("evaluate")
    p_eval.add_argument("--symbol", default=None)
    p_eval.add_argument("--store", default=None, help="JSONL store path override")

    p_sum = sub.add_parser("summary")
    p_sum.add_argument("--source", default=None)
    p_sum.add_argument("--symbol", default=None)
    p_sum.add_argument("--status", default="all", choices=["open", "closed", "all"])
    p_sum.add_argument("--store", default=None, help="JSONL store path override")

    args = parser.parse_args()
    if not args.command:
        parser.print_help()
        sys.exit(1)

    dispatch = {"record": cmd_record, "evaluate": cmd_evaluate, "summary": cmd_summary}
    result = dispatch[args.command](args)
    print(json.dumps(result, ensure_ascii=False, default=str))
    if isinstance(result, dict) and "error" in result:
        sys.exit(1)


if __name__ == "__main__":
    utf8_stdio()
    main()
