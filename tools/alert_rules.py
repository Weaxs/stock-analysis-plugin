#!/usr/bin/env python3
"""Stateless alert rule check — evaluate user rules against current market snapshot.

Does NOT store history, does NOT push, does NOT schedule. Host agent decides when to poll.
"""

import argparse
import json
import math
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _inproc import run_tool_fast as _run_json  # noqa: E402
from _stock_codes import detect_market  # noqa: E402
from _subproc import error_message, utf8_stdio

RULE_TYPES = {
    "price_below",
    "price_above",
    "change_pct_above",
    "change_pct_below",
    "volume_ratio_above",
    "anomaly",
    "risk_veto",
    "risk_level_at_least",
}


def _check_rule(rule: dict, quote: dict, tech: dict, anom: dict, risk: dict) -> dict | None:
    rtype = rule.get("type")
    value = rule.get("value")
    if not isinstance(rtype, str) or rtype not in RULE_TYPES:
        return {"rule": rtype, "triggered": False, "error": f"unknown rule type: {rtype}"}
    if rtype in ("price_below", "price_above", "change_pct_above", "change_pct_below", "volume_ratio_above"):
        try:
            if isinstance(value, bool) or not math.isfinite(float(value)):
                raise ValueError
        except (ValueError, TypeError):
            return {"rule": rtype, "triggered": False, "error": "Rule value must be a finite number"}

    price = quote.get("price")
    change_pct = quote.get("change_pct")

    if rtype == "price_below":
        if price is not None and value is not None and float(price) < float(value):
            return {
                "rule": rtype,
                "triggered": True,
                "value": value,
                "actual": price,
                "severity": "medium",
                "message": f"现价 {price} 跌破 {value}",
            }
    elif rtype == "price_above":
        if price is not None and value is not None and float(price) > float(value):
            return {
                "rule": rtype,
                "triggered": True,
                "value": value,
                "actual": price,
                "severity": "medium",
                "message": f"现价 {price} 突破 {value}",
            }
    elif rtype == "change_pct_above":
        if change_pct is not None and value is not None and float(change_pct) > float(value):
            return {
                "rule": rtype,
                "triggered": True,
                "value": value,
                "actual": change_pct,
                "severity": "medium",
                "message": f"涨幅 {change_pct}% 超过 {value}%",
            }
    elif rtype == "change_pct_below":
        if change_pct is not None and value is not None and float(change_pct) < float(value):
            return {
                "rule": rtype,
                "triggered": True,
                "value": value,
                "actual": change_pct,
                "severity": "medium",
                "message": f"跌幅 {change_pct}% 低于 {value}%",
            }
    elif rtype == "volume_ratio_above":
        vol_data = (tech or {}).get("volume", {})
        ratio = vol_data.get("volume_ratio")
        if ratio is not None and value is not None and float(ratio) > float(value):
            return {
                "rule": rtype,
                "triggered": True,
                "value": value,
                "actual": ratio,
                "severity": "medium",
                "message": f"量比 {ratio} 超过 {value}",
            }
    elif rtype == "anomaly":
        if not isinstance(value, str) or not value:
            return {"rule": rtype, "triggered": False, "error": "Anomaly type must be a nonempty string"}
        # value is an anomaly type string, e.g. "macd_golden_cross"
        anomalies = (anom or {}).get("anomalies", [])
        for a in anomalies:
            if a.get("type") == value:
                return {
                    "rule": rtype,
                    "triggered": True,
                    "value": value,
                    "severity": a.get("severity", "medium"),
                    "message": a.get("description", f"命中异动 {value}"),
                }
    elif rtype == "risk_veto":
        if (risk or {}).get("veto_buy"):
            return {"rule": rtype, "triggered": True, "severity": "high", "message": "风险筛查触发一票否决"}
    elif rtype == "risk_level_at_least":
        order = {"low": 0, "medium": 1, "high": 2}
        if not isinstance(value, str) or value not in order:
            return {"rule": rtype, "triggered": False, "error": "Risk threshold must be low/medium/high"}
        cur = order.get((risk or {}).get("risk_level"))
        want = order.get(value)
        if cur is not None and want is not None and cur >= want:
            return {
                "rule": rtype,
                "triggered": True,
                "value": value,
                "actual": (risk or {}).get("risk_level"),
                "severity": "high",
                "message": f"风险等级 {(risk or {}).get('risk_level')} ≥ {value}",
            }

    return None


def check_rules(symbol: str, rules: list[dict]) -> dict:
    if not isinstance(rules, list) or not rules or any(not isinstance(rule, dict) for rule in rules):
        return {"symbol": symbol, "error": "no rules provided"}

    needs_tech = any(r.get("type") == "volume_ratio_above" for r in rules)
    needs_anom = any(r.get("type") == "anomaly" for r in rules)
    needs_risk = any(r.get("type") in ("risk_veto", "risk_level_at_least") for r in rules)

    needs_quote = (
        needs_anom
        or needs_risk
        or any(r.get("type") in ("price_below", "price_above", "change_pct_above", "change_pct_below") for r in rules)
    )

    # Share one market snapshot while retaining 60-bar alerts and 120-bar risk analysis.
    with ThreadPoolExecutor(max_workers=4) as pool:
        jobs = {}
        if needs_quote:
            quote_job = pool.submit(_run_json, "stock_data.py", ["quote", symbol])
            jobs["quote"] = quote_job
        if needs_tech or needs_anom or needs_risk:
            from technical import analyze_records

            kline_job = pool.submit(
                _run_json,
                "stock_data.py",
                ["kline", symbol, "--period", "daily", "--count", "120" if needs_risk else "60"],
            )

            def analyze(count):
                records = kline_job.result()
                try:
                    return analyze_records(symbol, records[-count:] if isinstance(records, list) else records)
                except Exception as exc:
                    return {"error": f"Technical analysis failed ({type(exc).__name__})"}

            if needs_risk:
                from risk_screening import screen_risk

                technical_job = pool.submit(analyze, 120)

                def collect_risk():
                    try:
                        return screen_risk(
                            symbol, inputs={"quote": quote_job, "technical": technical_job}, run=_run_json
                        )
                    except Exception as exc:
                        return {"error": f"Risk analysis failed ({type(exc).__name__})"}

                jobs["risk"] = pool.submit(collect_risk)
            if needs_tech:
                jobs["tech"] = pool.submit(analyze, 60)
            if needs_anom:
                from anomaly_detect import detect_anomalies

                def anomalies():
                    records = kline_job.result()
                    try:
                        return detect_anomalies(
                            symbol,
                            records=records[-60:] if isinstance(records, list) else records,
                            quote=quote_job.result(),
                            run=_run_json,
                        )
                    except Exception as exc:
                        return {"error": f"Anomaly analysis failed ({type(exc).__name__})"}

                jobs["anom"] = pool.submit(anomalies)
        fetched = {key: future.result() for key, future in jobs.items()}
    fetched = {
        key: value if isinstance(value, dict) and "error" not in value else None for key, value in fetched.items()
    }
    quote = fetched.get("quote") or {}
    tech = fetched.get("tech")
    anom = fetched.get("anom")
    risk = fetched.get("risk")

    warnings = []
    if needs_quote and (not quote or quote.get("price") is None):
        warnings.append("quote fetch failed or missing price — price/change rules cannot fire")
    if needs_tech and not tech:
        warnings.append("technical analysis fetch failed — volume_ratio rules cannot fire")
    if needs_anom and not anom:
        warnings.append("anomaly fetch failed — anomaly rules cannot fire")
    if needs_risk and (not risk or risk.get("data_complete") is False or risk.get("risk_level") == "unknown"):
        warnings.append("risk screening fetch failed — risk rules cannot fire")

    hits = []
    evaluated = []
    for rule in rules:
        rtype = rule.get("type")
        missing = (
            (rtype in ("price_below", "price_above") and quote.get("price") is None)
            or (rtype in ("change_pct_below", "change_pct_above") and quote.get("change_pct") is None)
            or (rtype == "volume_ratio_above" and (tech or {}).get("volume", {}).get("volume_ratio") is None)
            or (rtype == "anomaly" and not isinstance((anom or {}).get("anomalies"), list))
            or (rtype == "risk_veto" and (risk or {}).get("veto_buy") is None)
            or (rtype == "risk_level_at_least" and (risk or {}).get("risk_level") not in ("low", "medium", "high"))
        )
        if missing:
            result = {"rule": rtype, "triggered": False, "error": "Required source data unavailable"}
        else:
            result = _check_rule(rule, quote, tech, anom, risk)
        if result is None:
            evaluated.append({"rule": rule.get("type"), "triggered": False})
        else:
            evaluated.append(result)
            if result.get("triggered"):
                hits.append(result)

    return {
        "meta": {
            "provider": "alert_rules",
            "fetched_at": datetime.now(timezone.utc).isoformat(),
            "freshness": "realtime_or_latest_trade_day",
            "fallback_used": False,
            "warnings": warnings,
        },
        "symbol": symbol,
        "market": detect_market(symbol),
        "triggered": len(hits) > 0,
        "hit_count": len(hits),
        "hits": hits,
        "evaluated": evaluated,
    }


def main():
    parser = argparse.ArgumentParser(description="Stateless alert rule check")
    sub = parser.add_subparsers(dest="command")
    p = sub.add_parser("check")
    p.add_argument("symbol")
    p.add_argument("--rules", help='JSON array of rules, or "-" for stdin')
    p.add_argument("--rules-b64", help="Base64-encoded JSON rules")

    args = parser.parse_args()
    if not args.command:
        parser.print_help()
        sys.exit(1)

    if args.rules_b64:
        import base64

        raw = base64.b64decode(args.rules_b64).decode("utf-8")
    elif args.rules == "-" or args.rules is None:
        raw = sys.stdin.read()
    else:
        raw = args.rules
    try:
        rules = json.loads(raw)
    except json.JSONDecodeError as e:
        print(json.dumps({"error": f"invalid rules JSON: {error_message(e)}"}, ensure_ascii=False))
        sys.exit(1)

    result = check_rules(args.symbol, rules)
    json.dump(result, sys.stdout, ensure_ascii=False, indent=2, default=str)
    print()
    if "error" in result:
        sys.exit(1)


if __name__ == "__main__":
    utf8_stdio()
    main()
