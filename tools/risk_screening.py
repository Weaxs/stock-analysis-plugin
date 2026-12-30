#!/usr/bin/env python3
"""Risk screening — 7-dimension risk checker for A-share stocks."""

import argparse
import json
import os
import re
import sys
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import date, timedelta

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import _cache
from _cache import DAY, cached
from _inproc import run_tool_fast as _run_tool
from _risk_form4 import (
    _f4_is_sell,
    _f4_make_ledger_entry,
    _f4_mark_reclassified,
    _f4_owner_key,
    _f4_reconcile_non_sells,
    _f4_reconcile_sells,
    _f4_resolve_accession_intents,
    _f4_sort_amendment_accessions,
    _f4_tx_date_iso,
    _safe_float,
)
from _stock_codes import detect_market
from _subproc import utf8_stdio
from trading_calendar import market_now

# --------------- Check 1: Valuation ---------------


_UNSET = object()


def check_valuation(symbol: str, *, quote=_UNSET) -> dict:
    if quote is _UNSET:
        quote = _run_tool("stock_data.py", ["quote", symbol]) or {}
    if not isinstance(quote, dict) or "error" in quote:
        quote = {}
    pe = _safe_float(quote.get("pe"))
    pb = _safe_float(quote.get("pb"))
    available = pe is not None or pb is not None
    result = {"pe": pe, "pb": pb, "status": "normal" if available else "unknown", "flags": [], "available": available}

    if pe is not None:
        if pe < 0:
            result["flags"].append(
                {"category": "valuation", "severity": "medium", "description": "PE为负，公司亏损", "source": "data"}
            )
            result["status"] = "warning"
        elif pe > 200:
            result["flags"].append(
                {
                    "category": "valuation",
                    "severity": "high",
                    "description": f"PE={pe:.1f}，估值极端偏高",
                    "source": "data",
                }
            )
            result["status"] = "extreme"
        elif pe > 100:
            result["flags"].append(
                {
                    "category": "valuation",
                    "severity": "medium",
                    "description": f"PE={pe:.1f}，估值偏高",
                    "source": "data",
                }
            )
            result["status"] = "warning"

    if pb is not None:
        if pb > 15:
            result["flags"].append(
                {
                    "category": "valuation",
                    "severity": "high",
                    "description": f"PB={pb:.1f}，市净率极端",
                    "source": "data",
                }
            )
            result["status"] = "extreme"
        elif pb > 10:
            result["flags"].append(
                {
                    "category": "valuation",
                    "severity": "medium",
                    "description": f"PB={pb:.1f}，市净率偏高",
                    "source": "data",
                }
            )
            if result["status"] == "normal":
                result["status"] = "warning"

    return result


# --------------- Check 2: Technical Warning ---------------


def check_technical(symbol: str, *, ta=_UNSET) -> dict:
    if ta is _UNSET:
        ta = _run_tool("technical.py", ["analyze", symbol])
    result = {"flags": [], "available": False}

    if not isinstance(ta, dict) or not ta or "error" in ta:
        return result

    signal = ta.get("buy_signal", "")
    score = _safe_float(ta.get("signal_score"))
    result["available"] = score is not None
    trend = (ta.get("trend") or {}).get("overall", "")

    if signal in ("STRONG_SELL",):
        result["flags"].append(
            {
                "category": "technical",
                "severity": "high",
                "description": f"技术信号: {signal}，评分 {score}",
                "source": "data",
            }
        )
    elif signal in ("SELL",):
        result["flags"].append(
            {
                "category": "technical",
                "severity": "medium",
                "description": f"技术信号: {signal}，评分 {score}",
                "source": "data",
            }
        )

    if trend == "bearish" and score is not None and score < 20:
        result["flags"].append(
            {
                "category": "technical",
                "severity": "high",
                "description": "技术面全面走弱（趋势空头+评分<20）",
                "source": "data",
            }
        )

    macd = ta.get("macd", {})
    if macd.get("cross") == "death_cross":
        result["flags"].append(
            {"category": "technical", "severity": "medium", "description": "MACD死叉", "source": "data"}
        )

    result["buy_signal"] = signal
    result["signal_score"] = score
    result["trend"] = trend
    return result


# --------------- Check 3: Lock-up Expiry ---------------


def _lockup_cache_key(symbol: str, today: str | None = None) -> str:
    day = today or market_now("CN").strftime("%Y-%m-%d")
    return f"lockup:v1:{symbol}:{day}"


def _read_cached_lockup(symbol: str) -> dict | None:
    import hashlib

    key = _lockup_cache_key(symbol)
    path = _cache.CACHE_DIR / f"{_cache._namespace_prefix('lockup')}-{hashlib.sha256(key.encode()).hexdigest()}.json"
    entry = _cache._read(path, DAY)
    data = entry.get("data") if isinstance(entry, dict) else None
    if (
        isinstance(data, dict)
        and isinstance(data.get("upcoming_30d"), list)
        and isinstance(data.get("flags"), list)
        and data.get("available") is True
    ):
        return data
    return None


def check_lockup(symbol: str, *, run=None) -> dict:
    hit = _read_cached_lockup(symbol)
    if hit is not None:
        return hit
    result = (run or _run_tool)("risk_screening.py", ["lockup", symbol], timeout=25)
    return (
        result
        if (
            isinstance(result, dict)
            and "error" not in result
            and isinstance(result.get("upcoming_30d"), list)
            and isinstance(result.get("flags"), list)
            and isinstance(result.get("available"), bool)
        )
        else {"upcoming_30d": [], "flags": [], "available": False}
    )


def _fetch_lockup(symbol: str) -> dict:
    unavailable = {"upcoming_30d": [], "flags": [], "available": False}
    # Anchor both the cache key and the 30-day window to the same China date so midnight crossings stay consistent.
    now = market_now("CN").replace(hour=0, minute=0, second=0, microsecond=0)
    today = now.strftime("%Y-%m-%d")
    cutoff = now + timedelta(days=30)

    def fetch():
        result = {"upcoming_30d": [], "flags": [], "available": False}
        try:
            import akshare as ak

            df = ak.stock_restricted_release_queue_em(symbol=symbol)
            if df is None:
                return None
            result["available"] = True
            if df.empty:
                return result

            date_col = None
            for c in df.columns:
                if "日期" in str(c) or "解禁" in str(c):
                    date_col = c
                    break
            if date_col is None and len(df.columns) > 0:
                date_col = df.columns[0]

            if date_col:
                import pandas as pd

                df[date_col] = pd.to_datetime(df[date_col], errors="coerce")
                upcoming = df[(df[date_col] >= now) & (df[date_col] <= cutoff)]
                if not upcoming.empty:
                    result["upcoming_30d"] = [str(d.date()) for d in upcoming[date_col].dropna()]
                    result["flags"].append(
                        {
                            "category": "lockup",
                            "severity": "medium",
                            "description": f"未来30天有{len(upcoming)}批限售股解禁",
                            "source": "data",
                        }
                    )
            return result
        except Exception:
            return None

    data = cached(_lockup_cache_key(symbol, today), DAY, fetch)
    return data if isinstance(data, dict) else unavailable


# --------------- Check 4-7: News-based risks ---------------


def _news_risk_queries(search_name: str, market: str) -> dict[str, str]:
    if market == "A":
        return {
            "insider": f"{search_name} 减持 股东减持",
            "earnings": f"{search_name} 业绩预告 亏损 下降",
            "regulatory": f"{search_name} 处罚 违规 监管 立案",
            "industry": f"{search_name} 行业政策 监管 限制",
        }
    if market == "HK":
        return {
            "insider": f"{search_name} insider selling stake reduction 减持",
            "earnings": f"{search_name} profit warning earnings miss 盈警",
            "regulatory": f"{search_name} SFC regulatory investigation penalty 监管",
            "industry": f"{search_name} industry regulation policy headwind",
        }
    return {
        "insider": f"{search_name} insider selling Form 4 sale",
        "earnings": f"{search_name} earnings miss guidance cut loss",
        "regulatory": f"{search_name} SEC investigation lawsuit antitrust fine",
        "industry": f"{search_name} industry regulation tariff headwind",
    }


def check_news_risks(symbol: str, name: str = "", *, run=None, market: str | None = None) -> dict:
    search_name = name if name else symbol
    resolved_market = market or detect_market(symbol)
    categories = _news_risk_queries(search_name, resolved_market)
    result = {"flags": [], "available": True}
    # four independent search_intel subprocesses — fan out concurrently (same
    # ThreadPoolExecutor pattern as gather._run_all); iterating `futures` in
    # declaration order keeps result keys and flags stably ordered
    with ThreadPoolExecutor(max_workers=len(categories)) as pool:
        futures = {
            cat: pool.submit(run or _run_tool, "search_intel.py", ["search", query, "--count", "3"])
            for cat, query in categories.items()
        }
        for cat, future in futures.items():
            data = future.result()
            items = []
            if isinstance(data, list):
                items = data
            elif isinstance(data, dict) and "error" not in data and isinstance(data.get("results"), list):
                items = data["results"]
            else:
                result["available"] = False

            result[cat] = items
            if items:
                result["flags"].append(
                    {
                        "category": cat,
                        "severity": "medium",
                        "description": f"发现{len(items)}条相关{_cat_cn(cat)}信息",
                        "source": "news",
                    }
                )
    return result


_HK_DISCLOSURE_HIGH_ALWAYS = ("清盘", "winding up", "监管调查", "investigation")
_HK_DISCLOSURE_SUSPENSION = ("停牌", "trading halt", "halt in trading", "suspension")
_HK_RESUMPTION_RE = re.compile(
    r"(resumption\s+of\s+trading|lifting\s+of\s+(?:trading\s+)?suspension|恢复买卖|复牌)",
    re.IGNORECASE,
)
_HK_LIFTING_PHRASE_RE = re.compile(r"lifting\s+of\s+(?:trading\s+)?suspension", re.IGNORECASE)
_HK_DISCLOSURE_MEDIUM = (
    "盈警",
    "盈利警告",
    "profit warning",
    "配售",
    "placing",
    "供股",
    "rights issue",
    "减持",
    "disposal",
)
_HK_SCREEN_TOP = 15


def check_hk_disclosures(symbol: str, *, run=None) -> dict:
    data = (run or _run_tool)(
        "value_data.py", ["announcements", symbol, "--category", "all", "--top", str(_HK_SCREEN_TOP)], timeout=25
    )
    result = {"matches": [], "flags": [], "available": False, "truncated": False, "warnings": []}
    if not isinstance(data, dict) or "error" in data or not isinstance(data.get("announcements"), list):
        return result
    announcements = data["announcements"]
    truncated = bool(data.get("truncated"))
    # Distinguish the intentional 15-row screening cap from an incomplete provider response (< 15 rows while truncated).
    provider_incomplete = truncated and len(announcements) < _HK_SCREEN_TOP
    result["truncated"] = truncated
    result["available"] = not provider_incomplete
    if provider_incomplete:
        result["warnings"].append("HKEX disclosure response was incomplete/truncated; coverage may miss risk filings")
    for item in announcements:
        title = str(item.get("title") or "")
        ann_type = str(item.get("type") or "")
        low = title.lower()
        type_low = ann_type.lower()
        sev = None
        is_resumption_only = (
            bool(_HK_RESUMPTION_RE.search(title))
            and not any(
                k in _HK_LIFTING_PHRASE_RE.sub("", low) for k in ("trading halt", "halt in trading", "suspension")
            )
            and "停牌" not in title.replace("复牌", "")
        )
        has_suspension = any(
            k in low or k in title or k in type_low or k in ann_type for k in _HK_DISCLOSURE_SUSPENSION
        )
        if any(k in low or k in title for k in _HK_DISCLOSURE_HIGH_ALWAYS) or (
            not is_resumption_only and has_suspension
        ):
            sev = "high"
        elif any(k in low or k in title for k in _HK_DISCLOSURE_MEDIUM):
            sev = "medium"
        if sev:
            result["matches"].append({"date": item.get("date"), "title": title, "severity": sev})
    if any(m["severity"] == "high" for m in result["matches"]):
        count = sum(1 for m in result["matches"] if m["severity"] == "high")
        result["flags"].append(
            {
                "category": "disclosure",
                "severity": "high",
                "description": f"港交所近期发现{count}条高风险公告（停牌/清盘/调查类）",
                "source": "data",
            }
        )
    elif result["matches"]:
        result["flags"].append(
            {
                "category": "disclosure",
                "severity": "medium",
                "description": f"港交所近期发现{len(result['matches'])}条风险相关公告（盈警/配售/减持类）",
                "source": "data",
            }
        )
    return result


def check_us_insider_trades(symbol: str, *, run=None) -> dict:
    if not os.environ.get("SEC_USER_AGENT"):
        return {
            "sales_90d": None,
            "flags": [],
            "available": False,
            "configured": False,
            "truncated": False,
            "warnings": [],
        }
    data = (run or _run_tool)("sec_edgar.py", ["insider_trades", symbol, "--days", "90", "--top", "10"], timeout=30)
    result = {"sales_90d": 0, "flags": [], "available": False, "configured": True, "truncated": False, "warnings": []}
    if not isinstance(data, dict) or "error" in data or not isinstance(data.get("transactions"), list):
        return result
    truncated = bool(data.get("truncated"))
    sec_warnings = [str(w) for w in (data.get("warnings") or []) if w]
    result["truncated"] = truncated
    result["warnings"] = sec_warnings

    def _is_amendment_advisory(warning: str) -> bool:
        low = warning.lower()
        return "amendment" in low and "do not double-count" in low and "unavailable" not in low

    retrieval_warnings = [w for w in sec_warnings if not _is_amendment_advisory(w)]
    result["available"] = not truncated and not retrieval_warnings
    txs = [tx for tx in data["transactions"] if isinstance(tx, dict)]

    raw_cutoff = str(data.get("since_filing_date") or "").strip()[:10]
    try:
        tx_cutoff = date.fromisoformat(raw_cutoff).isoformat() if raw_cutoff else None
    except ValueError:
        tx_cutoff = None
    if tx_cutoff is None:
        tx_cutoff = (market_now("US").date() - timedelta(days=90)).isoformat()

    all_orig = [tx for tx in txs if str(tx.get("form") or "").upper() != "4/A"]
    all_amend = [tx for tx in txs if str(tx.get("form") or "").upper() == "4/A"]
    has_amendments = bool(all_amend) or any(
        "amendment" in w.lower() or "double-count" in w.lower() for w in sec_warnings
    )

    ledger: list[dict] = [_f4_make_ledger_entry(tx, from_orig=True) for tx in all_orig if _f4_is_sell(tx)]
    non_sell_histories: list[list[dict]] = [[tx] for tx in all_orig if not _f4_is_sell(tx)]
    affected_owners: set[tuple] = set()
    unaligned_global = has_amendments and not all_amend

    def _mark_uncertain(tx: dict) -> None:
        nonlocal unaligned_global
        ok = _f4_owner_key(tx)
        if ok != ("",):
            affected_owners.add(ok)
        else:
            unaligned_global = True

    sorted_acc_items, order_uncertain_txs = _f4_sort_amendment_accessions(all_amend)
    for tx in order_uncertain_txs:
        _mark_uncertain(tx)

    for _acc, acc_rows in sorted_acc_items:
        intents, ambig_flags, row_texts, unresolved_conversions, independent_gift_additions = (
            _f4_resolve_accession_intents(acc_rows, ledger, non_sell_histories)
        )
        acc_sells: list[tuple[dict, tuple[bool, bool], bool, str]] = []
        acc_non_sells: list[tuple[dict, tuple[bool, bool], bool, str, bool, bool]] = []
        for i, (tx, intent, is_ambig, rtext) in enumerate(zip(acc_rows, intents, ambig_flags, row_texts)):
            if is_ambig:
                _mark_uncertain(tx)
            if _f4_is_sell(tx):
                acc_sells.append((tx, intent, is_ambig, rtext))
            else:
                acc_non_sells.append(
                    (tx, intent, is_ambig, rtext, i in unresolved_conversions, i in independent_gift_additions)
                )

        prior_len = len(ledger)
        acc_matched_ns, pending_reclassifications = _f4_reconcile_non_sells(
            ledger, non_sell_histories, acc_non_sells, prior_len, _mark_uncertain
        )
        _f4_reconcile_sells(ledger, acc_sells, prior_len, _mark_uncertain, excluded_entries=acc_matched_ns)
        for target, gtx in pending_reclassifications:
            _f4_mark_reclassified(ledger, target, gtx)

    active_sales = [entry for entry in ledger if not entry["reclassified"]]
    recent_active_sales: list[dict] = []
    has_undated_sale = False
    for entry in active_sales:
        td = _f4_tx_date_iso(entry["tx"])
        if td is None:
            has_undated_sale = True
        elif td >= tx_cutoff:
            recent_active_sales.append(entry)

    dedup_sales = len(recent_active_sales)
    unaffected_orig_sells = (
        0
        if unaligned_global
        else sum(
            1
            for entry in recent_active_sales
            if entry["from_orig"] and _f4_owner_key(entry["tx"]) not in affected_owners
        )
    )
    result["sales_90d"] = dedup_sales
    result["amendments_present"] = has_amendments
    result["count_uncertain"] = bool(has_undated_sale or affected_owners or unaligned_global)
    if has_undated_sale:
        sec_warnings.append(
            "SEC Form 4 sales with missing or invalid transaction dates were excluded from the 90-day count"
        )
    if affected_owners or unaligned_global:
        sec_warnings.append(
            "SEC Form 4/A amendments include unlinked or ambiguous revisions; insider sale count is uncertain"
        )
    # Only trigger high-severity buy veto when reconciled, unaffected original Form 4 sells reach threshold.
    if unaffected_orig_sells >= 6:
        result["flags"].append(
            {
                "category": "insider",
                "severity": "high",
                "description": f"近90日 SEC Form 4 记录到 {dedup_sales} 笔内部人卖出",
                "source": "data",
            }
        )
    elif dedup_sales >= 3:
        note = (
            "（含 Form 4/A 修订申报，未因未对齐/可能重复记录触发一票否决）"
            if has_amendments and dedup_sales >= 6
            else ""
        )
        result["flags"].append(
            {
                "category": "insider",
                "severity": "medium",
                "description": f"近90日 SEC Form 4 记录到 {dedup_sales} 笔内部人卖出{note}",
                "source": "data",
            }
        )
    return result


def _cat_cn(cat: str) -> str:
    return {"insider": "内部人减持", "earnings": "业绩预警", "regulatory": "监管处罚", "industry": "行业政策"}.get(
        cat, cat
    )


# --------------- Scoring ---------------


def compute_risk(flags: list) -> dict:
    score = 0
    for f in flags:
        sev = f.get("severity", "low")
        if sev == "high":
            score += 30
        elif sev == "medium":
            score += 15
        else:
            score += 5
    score = min(score, 100)

    if score >= 60:
        risk_level = "high"
    elif score >= 30:
        risk_level = "medium"
    else:
        risk_level = "low"

    veto_buy = any(f.get("severity") == "high" for f in flags)
    return {"risk_score": score, "risk_level": risk_level, "veto_buy": veto_buy}


# --------------- Main entry ---------------


def screen_risk(symbol: str, name: str = "", *, inputs=None, run=None) -> dict:
    market = detect_market(symbol)
    if market not in ("A", "HK", "US"):
        return {
            "symbol": symbol,
            "name": name,
            "market": market,
            "error": f"screen_risk only supports A, HK, and US markets (got {market})",
        }
    inputs = inputs or {}

    def supplied(key):
        value = inputs[key]
        return value.result() if isinstance(value, Future) else value

    with ThreadPoolExecutor(max_workers=4) as pool:
        valuation = pool.submit(
            lambda: check_valuation(symbol, quote=supplied("quote")) if "quote" in inputs else check_valuation(symbol)
        )
        technical = pool.submit(
            lambda: (
                check_technical(symbol, ta=supplied("technical")) if "technical" in inputs else check_technical(symbol)
            )
        )
        market_specific = None
        if market == "A":
            market_specific = pool.submit(check_lockup, symbol, **({"run": run} if run else {}))
        elif market == "HK":
            market_specific = pool.submit(check_hk_disclosures, symbol, **({"run": run} if run else {}))
        elif market == "US":
            market_specific = pool.submit(check_us_insider_trades, symbol, **({"run": run} if run else {}))
        searches = pool.submit(check_news_risks, symbol, name, market=market, **({"run": run} if run else {}))
        val = valuation.result()
        tech = technical.result()
        extra = market_specific.result() if market_specific is not None else None
        news = searches.result()
    all_flags = []
    checks = {}
    warnings = []

    checks["valuation"] = {k: val[k] for k in ("pe", "pb", "status", "available")}
    all_flags.extend(val["flags"])

    checks["technical"] = {
        "buy_signal": tech.get("buy_signal"),
        "signal_score": tech.get("signal_score"),
        "trend": tech.get("trend"),
        "available": tech["available"],
    }
    all_flags.extend(tech["flags"])

    if market == "A":
        checks["lockup"] = {"upcoming_30d": extra["upcoming_30d"], "available": extra["available"]}
        all_flags.extend(extra["flags"])
    else:
        checks["lockup"] = {"applicable": False, "upcoming_30d": [], "available": True}
        if market == "HK":
            checks["disclosures"] = {
                "matches": extra["matches"],
                "available": extra["available"],
                "truncated": extra.get("truncated", False),
            }
            all_flags.extend(extra["flags"])
            warnings.extend(extra.get("warnings") or [])
        elif market == "US":
            checks["insider_trades"] = {
                "sales_90d": extra["sales_90d"],
                "available": extra["available"],
                "configured": extra["configured"],
                "truncated": extra.get("truncated", False),
                "count_uncertain": extra.get("count_uncertain", False),
            }
            all_flags.extend(extra["flags"])
            if not extra["configured"]:
                warnings.append("SEC_USER_AGENT not set; SEC Form 4 insider trade risk check skipped")
            else:
                if extra.get("truncated"):
                    warnings.append("SEC Form 4 filings were truncated at top 10; insider sales coverage is incomplete")
                warnings.extend(extra.get("warnings") or [])

    checks["news_risks"] = {k: v for k, v in news.items() if k != "flags"}
    all_flags.extend(news["flags"])

    risk = compute_risk(all_flags)
    missing = [
        key
        for key, value in checks.items()
        if not value.get("available") and not (key == "insider_trades" and value.get("configured") is False)
    ]
    complete = not missing
    warnings.extend(f"{key} risk data unavailable or incomplete" for key in missing)
    return {
        "symbol": symbol,
        "name": name,
        "market": market,
        "risk_level": "unknown" if missing and risk["risk_level"] == "low" else risk["risk_level"],
        "risk_score": risk["risk_score"] if all_flags or complete else None,
        "veto_buy": risk["veto_buy"] if risk["veto_buy"] or complete else None,
        "data_complete": complete,
        "warnings": warnings,
        "flags": all_flags,
        "checks": checks,
    }


def main():
    parser = argparse.ArgumentParser(description="Risk screening tool")
    sub = parser.add_subparsers(dest="command")

    p_screen = sub.add_parser("screen")
    p_screen.add_argument("symbol")
    p_screen.add_argument("--name", default="")
    p_lockup = sub.add_parser("lockup", help="Internal bounded lockup query")
    p_lockup.add_argument("symbol")

    args = parser.parse_args()
    if not args.command:
        parser.print_help()
        sys.exit(1)

    if args.command == "screen":
        result = screen_risk(args.symbol, args.name)
        print(json.dumps(result, ensure_ascii=False, default=str))
        if isinstance(result, dict) and "error" in result:
            sys.exit(1)
    elif args.command == "lockup":
        print(json.dumps(_fetch_lockup(args.symbol), ensure_ascii=False, default=str))


if __name__ == "__main__":
    utf8_stdio()
    main()
