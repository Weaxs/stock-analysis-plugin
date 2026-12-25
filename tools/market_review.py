#!/usr/bin/env python3
"""Market review — daily market overview with temperature scoring.

Review archive: `render_market_report --save` appends the report object to a
JSONL store so `history` can answer longitudinal questions. Store path:
$STOCK_REVIEW_STORE, else ~/.stock-analysis/reviews.jsonl (pathlib.Path.home(),
cross-platform). `history` accepts --store PATH to override (tests point it at
tmp_path).
"""

import argparse
import json
import math
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import trading_calendar
from _data_quality import build_data_quality, extract_block_meta
from _inproc import run_tool_fast as _run_tool
from _subproc import command_timeout, error_message, utf8_stdio
from signal_tracker import _append_record, _load_records, _store_lock
from trading_calendar import market_now


def _index_change(row):
    value = row.get("change_pct") if isinstance(row, dict) else None
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) else None


def calc_temperature(stats: dict, indices: list) -> dict:
    """Calculate market temperature score from breadth, index change, and limit data."""
    scores = []
    weights = []

    if stats and "up_count" in stats and "down_count" in stats:
        up = stats["up_count"] or 0
        down = stats["down_count"] or 0
        total = up + down
        if total > 0:
            breadth = up / total * 100
            scores.append(breadth)
            weights.append(0.45)

    if indices and isinstance(indices, list):
        changes = [value for row in indices if (value := _index_change(row)) is not None]
        if changes:
            avg_change = sum(changes) / len(changes)
            index_score = max(0, min(100, 50 + avg_change * 12))
            scores.append(index_score)
            weights.append(0.35)

    if stats:
        limit_up = stats.get("limit_up_count", 0) or 0
        limit_down = stats.get("limit_down_count", 0) or 0
        limit_total = limit_up + limit_down
        if limit_total > 0:
            limit_score = limit_up / limit_total * 100
            scores.append(limit_score)
            weights.append(0.20)

    if not scores:
        return {"score": None, "level": "unknown", "signal": "unknown"}

    total_weight = sum(weights)
    temperature = sum(s * w for s, w in zip(scores, weights)) / total_weight

    if temperature >= 60:
        level, signal = "constructive", "green"
    elif temperature >= 40:
        level, signal = "neutral", "yellow"
    else:
        level, signal = "weak", "red"

    return {"score": round(temperature, 1), "level": level, "signal": signal}


def _cn_breadth_session() -> str | None:
    phase = trading_calendar.market_phase("CN")
    day, state, reason = phase.get("date"), phase.get("phase"), phase.get("trading_day_reason")
    if not day:
        return None
    if (state == "closed" and reason in ("holiday", "weekend")) or (state == "pre_market" and reason == "trading_day"):
        assumed = []
        prior = trading_calendar.prev_trading_days("CN", count=1, from_date=day, assumed=assumed)
        return prior[0] if prior and not assumed else None
    if reason == "trading_day" and state in ("morning", "lunch_break", "afternoon", "intraday", "post_market"):
        return day
    return None


def _cn_index_trade_date(value: str | None) -> str | None:
    if not isinstance(value, str):
        return None
    try:
        # Python 3.10's fromisoformat does not accept the UTC `Z` suffix.
        stamp = datetime.fromisoformat(value[:-1] + "+00:00" if value.endswith("Z") else value)
        if stamp.tzinfo is not None:
            stamp = stamp.astimezone(ZoneInfo("Asia/Shanghai"))
        return stamp.date().isoformat()  # Naive CN quotes already use exchange-local time.
    except (ValueError, OverflowError):
        return None


def market_temperature(market: str, stats: dict | None, indices: list | None) -> tuple[dict, list[str]]:
    """Combine A-share inputs only when both dates match the confirmed trading session."""
    if market != "A":
        return calc_temperature(stats, indices), []

    if not isinstance(stats, dict) or "error" in stats:
        stats = None
    try:
        trade_date = date.fromisoformat(stats.get("trade_date")).isoformat() if stats else None
    except (TypeError, ValueError):
        trade_date = None

    dated, undated = [], []
    for row in indices if isinstance(indices, list) else []:
        if _index_change(row) is None or "error" in row:
            continue
        quote_date = _cn_index_trade_date(row.get("data_as_of"))
        if quote_date:
            dated.append((quote_date, row))
        else:
            undated.append(row)

    session = None
    if trade_date or dated:
        with suppress(Exception):  # Do not treat a guessed session as confirmed.
            session = _cn_breadth_session()

    confirmed_breadth = stats if session and trade_date == session else None
    confirmed_indices = [row for quote_date, row in dated if quote_date == session]
    temperature = calc_temperature(confirmed_breadth, confirmed_indices)
    use_undated = bool(undated) and temperature["score"] is None
    if use_undated:
        temperature = calc_temperature(None, undated)
    warnings = []
    if undated:
        limitation = "using index-only sentiment" if use_undated else "excluded from sentiment"
        warnings.append(f"Index quote timestamps unavailable or invalid; {limitation}; freshness is not verified")
    off_session = sorted({quote_date for quote_date, _ in dated if quote_date != session})
    if off_session:
        reason = (
            f"quote trade date(s) {', '.join(off_session)} does not match session {session}"
            if session
            else "session date is unconfirmed"
        )
        warnings.append(f"A-share indices excluded: {reason}")
    if stats and not confirmed_breadth:
        if not trade_date:
            reason = "breadth trade date is unknown"
        elif not session:
            reason = "session date is unconfirmed"
        else:
            reason = f"breadth trade date {trade_date} does not match session {session}"
        fallback = "using index-only sentiment" if confirmed_indices or use_undated else "no usable index changes"
        warnings.append(f"A-share breadth excluded: {reason}; {fallback}")
    elif confirmed_breadth and not confirmed_indices and not use_undated and temperature["score"] is not None:
        warnings.append("No confirmed A-share index changes; using breadth-only sentiment")
    return temperature, warnings


def _signal_to_stance(signal: str) -> str | None:
    return {"green": "offensive", "yellow": "balanced", "red": "defensive"}.get(signal)


def review_market(market: str = "A", *, run=None) -> dict:
    """Gather market data and compute review for a single market."""
    tasks = {}

    if market == "A":
        tasks["indices"] = ("stock_data.py", ["market_indices", "--region", "cn"])
        tasks["stats"] = ("stock_data.py", ["market_stats"])
        tasks["sectors"] = ("stock_data.py", ["sector_rankings", "--top", "5", "--direction", "both"])
        # query 含空格，必须保持单个 argv 元素
        tasks["news"] = ("search_intel.py", ["search", "A股 今日 市场"])
        tasks["regime"] = ("market_regime.py", ["detect", "A"])
    elif market == "HK":
        tasks["indices"] = ("stock_data.py", ["market_indices", "--region", "hk"])
        tasks["news"] = ("search_intel.py", ["search", "港股 今日 市场"])
        tasks["regime"] = ("market_regime.py", ["detect", "HK"])
    elif market == "US":
        tasks["indices"] = ("stock_data.py", ["market_indices", "--region", "us"])
        tasks["news"] = ("search_intel.py", ["search", "美股 今日 市场"])
        tasks["regime"] = ("market_regime.py", ["detect", "US"])
    else:
        return {"error": f"Unknown market: {market}"}

    results = {}
    with ThreadPoolExecutor(max_workers=5) as executor:
        futures = {
            key: executor.submit(run or _run_tool, script, args, command_timeout(script, args))
            for key, (script, args) in tasks.items()
        }
        for key, future in futures.items():
            try:
                results[key] = future.result(timeout=300)
            except Exception:
                results[key] = None

    temperature, sentiment_warnings = market_temperature(market, results.get("stats"), results.get("indices"))

    def _is_unavailable(key: str, value) -> bool:
        return (
            not value
            or (isinstance(value, dict) and "error" in value)
            or (key == "indices" and isinstance(value, list) and any(_index_change(row) is None for row in value))
            or (key == "sectors" and isinstance(value, dict) and not value.get("top") and not value.get("bottom"))
            or (
                isinstance(value, list)
                and any(
                    isinstance(row, dict) and ("error" in row or row.get("note") == "data unavailable") for row in value
                )
            )
        )

    missing_parts = [key for key, value in results.items() if _is_unavailable(key, value)]
    warnings = [f"{key} data unavailable" for key in missing_parts]
    stats = results.get("stats")
    if isinstance(stats, dict):
        warnings.extend(stats.get("warnings", []))
    warnings.extend(sentiment_warnings)
    if temperature["score"] is None:
        warnings.append("Insufficient market data to determine temperature or strategy stance")

    meta_blocks = list(results.values())
    sectors = results.get("sectors")
    if isinstance(sectors, dict):
        for side in ("top", "bottom"):
            if isinstance(sectors.get(side), list):
                meta_blocks.append(sectors[side])
    meta_info = extract_block_meta(meta_blocks)
    fallback_used = meta_info["fallback_used"]
    fallback_reasons = [meta_info["fallback_reason"]] if meta_info["fallback_reason"] else []
    if isinstance(stats, dict) and stats.get("source") in {"legu", "tradingview_rank", "tencent_backup"}:
        fallback_used = True
        if not stats.get("fallback_reason"):
            fallback_reasons.append(f"stats used backup source ({stats['source']})")
    if fallback_used and not fallback_reasons:
        for key, value in results.items():
            blocks = [value]
            if key == "sectors" and isinstance(value, dict):
                blocks.extend(v for v in (value.get("top"), value.get("bottom")) if isinstance(v, list))
            if extract_block_meta(blocks)["fallback_used"]:
                fallback_reasons.append(f"{key} used backup source")
    comparability_notes = (
        [f"{market} market review excludes A-share-only breadth/sector components"] if market != "A" else []
    )
    data_quality = build_data_quality(
        as_of=meta_info["as_of"],
        source=meta_info["source"],
        fallback_used=fallback_used,
        fallback_reason="; ".join(dict.fromkeys(fallback_reasons)) or None,
        missing=missing_parts,
        comparability=comparability_notes,
        limitations=warnings,
    )

    output = {
        "market": market,
        "date": market_now("CN" if market == "A" else market).strftime("%Y-%m-%d"),
        "indices": results.get("indices"),
        "stats": results.get("stats"),
        "sectors": results.get("sectors"),
        "news": results.get("news"),
        "regime": results.get("regime"),
        "temperature": temperature,
        "strategy_stance": _signal_to_stance(temperature["signal"]),
        "warnings": warnings,
        "data_quality": data_quality,
    }
    return output


def review_all() -> list:
    """Review all markets concurrently while keeping A/HK/US order."""
    markets = ["A", "HK", "US"]
    with ThreadPoolExecutor(max_workers=len(markets)) as pool:
        futures = [pool.submit(review_market, m) for m in markets]
        return [future.result() for future in futures]


def _default_store() -> Path:
    env = os.environ.get("STOCK_REVIEW_STORE")
    return Path(env) if env else Path.home() / ".stock-analysis" / "reviews.jsonl"


def save_review(report: dict, store: Path | None = None) -> dict:
    """Append one review report object to the JSONL archive (side effect of render --save)."""
    store = store or _default_store()
    try:
        with _store_lock(store):
            _append_record(store, report)
    except (OSError, ValueError) as e:
        return {"error": error_message(e)}
    return {"saved": True, "date": report.get("review_date") or report.get("date")}


def cmd_history(args) -> dict:
    """Recent archived reviews, newest first. Empty store -> clean empty list."""
    try:
        store = Path(args.store) if args.store else _default_store()
        with _store_lock(store):
            records = _load_records(store)
    except (OSError, UnicodeDecodeError) as e:
        # store is a directory / not UTF-8 — same clean-error contract as save_review
        return {"error": error_message(e)}
    limit = max(args.limit, 0)
    recent = records[-limit:][::-1] if limit else []
    return {"count": len(recent), "records": recent}


def main():
    parser = argparse.ArgumentParser(description="Market review tool")
    sub = parser.add_subparsers(dest="command")

    p_review = sub.add_parser("review")
    p_review.add_argument("--market", default="A", choices=["A", "HK", "US", "all"])

    p_hist = sub.add_parser("history", help="Read archived market reviews (newest first)")
    p_hist.add_argument("--limit", default="10", help="Max archived entries to return (default 10)")
    p_hist.add_argument("--store", default=None, help="JSONL store path override")

    args = parser.parse_args()
    if not args.command:
        parser.print_help()
        sys.exit(1)

    if args.command == "review":
        result = review_all() if args.market == "all" else review_market(args.market)
    else:  # history
        try:
            args.limit = int(args.limit)
        except ValueError:
            print(json.dumps({"error": "limit must be an integer"}))
            sys.exit(2)
        result = cmd_history(args)
    print(json.dumps(result, ensure_ascii=False, default=str))


if __name__ == "__main__":
    utf8_stdio()
    main()
