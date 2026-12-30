#!/usr/bin/env python3
"""Watchlist context builder — condense watchlist analysis into agent-friendly summaries.

Not a report renderer. Outputs per-symbol score/trend/anomalies/risk + suggested next tools,
so the host agent can decide what to do next (write daily briefing, dig deeper, alert, etc.).
"""

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _data_quality import build_data_quality, extract_block_meta, summarize_data_quality
from _inproc import run_tool_fast as _run_json  # noqa: E402
from _stock_codes import detect_market  # noqa: E402
from _subproc import scrub_secrets, utf8_stdio
from gather import Collection
from market_review import review_market
from watchlist import analyze_watchlist, has_analysis_data, unique_symbols


def detect_anomalies(*args, **kwargs):
    from anomaly_detect import detect_anomalies as _detect_anomalies

    return _detect_anomalies(*args, **kwargs)


def _suggest_next_tools(market: str, trend: str, anomalies: list, risk_level: str) -> list:
    tools = []
    high_anoms = [a for a in anomalies if a.get("severity") == "high"]

    if market == "A" and (trend == "bullish" or high_anoms):
        tools.append("get_capital_flow")
    if high_anoms:
        tools.append("search_comprehensive_intel")
    if risk_level in ("high", "medium"):
        tools.append("screen_risk")
    if trend == "bullish":
        tools.append("get_technical_analysis")
    if any(a.get("type", "").startswith("volume_") for a in anomalies):
        tools.append("get_volume_analysis")
    # dedupe, preserve order
    seen = set()
    return [t for t in tools if not (t in seen or seen.add(t))]


def _build_item(symbol: str, data: dict | None, *, session=None) -> dict:
    if not has_analysis_data(data):
        return {
            "symbol": symbol,
            "error": "no data",
            "data_quality": build_data_quality(
                missing=["quote", "kline", "technical", "risk", "anomalies"],
                limitations=[f"{symbol}: no valid quote, kline, or technical data"],
            ),
        }

    tech = data.get("technical") or {}
    risk = data.get("risk") or {}

    # anomalies — separate call (watchlist gather doesn't include them)
    if "kline" in data and "quote" in data:
        records = data["kline"]
        try:
            anom_result = detect_anomalies(
                symbol,
                records=records[-60:] if isinstance(records, list) else records,
                quote=data["quote"],
                run=session.json if session is not None else None,
            )
        except Exception as exc:
            anom_result = {"error": f"Anomaly analysis failed ({type(exc).__name__})"}
    else:
        anom_result = _run_json("anomaly_detect.py", ["detect", symbol], preserve_errors=True)
    anomaly_ok = (
        isinstance(anom_result, dict) and "error" not in anom_result and isinstance(anom_result.get("anomalies"), list)
    )
    anomalies = anom_result["anomalies"] if anomaly_ok else []
    anomaly_error = None
    if not anomaly_ok:
        error = anom_result.get("error") if isinstance(anom_result, dict) else None
        anomaly_error = scrub_secrets(error) if isinstance(error, str) else "Anomaly data unavailable"

    score = tech.get("signal_score")
    trend = (tech.get("trend") or {}).get("overall") or "unknown"
    risk_level = risk.get("risk_level", "unknown")
    veto = risk.get("veto_buy")
    buy_signal = tech.get("buy_signal")
    market = detect_market(symbol)

    quote = data.get("quote") or {}
    item_warnings = [f"Anomaly detection unavailable: {anomaly_error}"] if anomaly_error else []
    if isinstance(risk, dict):
        for w in risk.get("warnings") or []:
            if isinstance(w, str) and w.strip() and w.strip() not in item_warnings:
                item_warnings.append(w.strip())
    risk_complete = not (isinstance(risk, dict) and risk.get("data_complete") is False)
    missing_fields = [
        name
        for name, ok in (
            ("quote", bool(quote) and "error" not in quote and quote.get("price") is not None),
            ("technical", bool(tech) and "error" not in tech and score is not None),
            ("risk", bool(risk) and "error" not in risk and risk_level != "unknown" and risk_complete),
            ("anomalies", anomaly_ok),
        )
        if not ok
    ]
    meta_info = extract_block_meta((quote, data.get("kline"), tech, risk))
    as_of = meta_info["as_of"]
    if not as_of and isinstance(data.get("kline"), list) and data["kline"]:
        last_bar = data["kline"][-1]
        if isinstance(last_bar, dict) and isinstance(last_bar.get("date"), str):
            as_of = last_bar["date"]

    item_quality = build_data_quality(
        as_of=as_of,
        source=meta_info["source"],
        fallback_used=meta_info["fallback_used"],
        fallback_reason=meta_info["fallback_reason"],
        missing=missing_fields,
        limitations=[f"{symbol}: {w}" for w in item_warnings],
    )

    return {
        "symbol": symbol,
        "market": market,
        "name": quote.get("name"),
        "price": quote.get("price"),
        "change_pct": quote.get("change_pct"),
        "score": score,
        "trend": trend,
        "buy_signal": buy_signal,
        "risk_level": risk_level,
        "veto_buy": veto,
        "anomalies": [
            {"type": a.get("type"), "severity": a.get("severity"), "direction": a.get("direction")} for a in anomalies
        ],
        "anomaly_count": len(anomalies) if anomaly_ok else None,
        "anomaly_status": "ok" if anomaly_ok else "unavailable",
        "anomaly_error": anomaly_error,
        "warnings": item_warnings,
        "data_quality": item_quality,
        "next_tools": _suggest_next_tools(market, trend, anomalies, risk_level),
    }


def build_context(symbols: list[str], include_market_review: bool = False, workers: int = 3) -> dict:
    symbols = unique_symbols(symbols)
    items_by_symbol = {}
    with Collection() as session:

        def ready(symbol, data):
            items_by_symbol[symbol] = _build_item(symbol, data, session=session)

        raw = analyze_watchlist(symbols, workers=workers, session=session, on_result=ready)
        if "error" in raw:
            return raw
        results = raw.get("results", {})
        # Also supports pre-collected watchlists supplied by callers/tests.
        for symbol in symbols:
            if symbol not in items_by_symbol:
                ready(symbol, results.get(symbol))
        items = [items_by_symbol[symbol] for symbol in symbols]

        markets_present = sorted({i.get("market") for i in items if i.get("market")})
        comp_notes = (
            [
                f"Mixed markets ({', '.join(markets_present)}) have different trading hours, currencies, and disclosure calendars"
            ]
            if len(markets_present) > 1
            else []
        )
        top_warnings = [f"{i['symbol']}: {warning}" for i in items for warning in i.get("warnings", [])]
        review = {}
        if include_market_review:
            from concurrent.futures import ThreadPoolExecutor

            if len(markets_present) > 1:
                with ThreadPoolExecutor(max_workers=len(markets_present)) as pool:
                    futures = {m: pool.submit(review_market, m, run=session.json) for m in markets_present}
                    for m, future in futures.items():
                        r = future.result()
                        if r and "error" not in r:
                            review[m] = r
            else:
                for m in markets_present:
                    r = review_market(m, run=session.json)
                    if r and "error" not in r:
                        review[m] = r

        quality_inputs = [i.get("data_quality") or {} for i in items]
        quality_inputs.extend(r["data_quality"] for r in review.values() if isinstance(r.get("data_quality"), dict))
        top_quality = summarize_data_quality(quality_inputs, comparability=comp_notes)

        output = {
            "meta": {
                "provider": "watchlist_context",
                "fetched_at": datetime.now(timezone.utc).isoformat(),
                "freshness": "realtime_or_latest_trade_day",
                "fallback_used": top_quality["fallback_used"],
                "warnings": top_warnings,
            },
            "data_quality": top_quality,
            "summary": {
                "total": len(symbols),
                "success": sum(1 for i in items if "error" not in i and i.get("anomaly_status") == "ok"),
                "partial": sum(1 for i in items if "error" not in i and i.get("anomaly_status") == "unavailable"),
                "failed": sum(1 for i in items if "error" in i),
                "high_risk_count": sum(1 for i in items if i.get("risk_level") == "high"),
                "veto_count": sum(1 for i in items if i.get("veto_buy")),
            },
            "items": items,
        }
        if include_market_review:
            output["market_review"] = review
        return output


def main():
    parser = argparse.ArgumentParser(description="Build watchlist context for host agent")
    sub = parser.add_subparsers(dest="command")

    p = sub.add_parser("build")
    p.add_argument("symbols", help="Comma-separated symbols")
    p.add_argument(
        "--include-market-review",
        action="store_true",
        help="Also fetch market review per involved market",
    )
    p.add_argument("--workers", type=int, default=3)

    args = parser.parse_args()
    if not args.command:
        parser.print_help()
        sys.exit(1)

    codes = [c.strip() for c in args.symbols.split(",") if c.strip()]
    if not codes:
        print(json.dumps({"error": "No valid symbols"}))
        sys.exit(1)

    result = build_context(codes, include_market_review=args.include_market_review, workers=args.workers)
    json.dump(result, sys.stdout, ensure_ascii=False, indent=2, default=str)
    print()
    if "error" in result:
        sys.exit(1)


if __name__ == "__main__":
    utf8_stdio()
    main()
