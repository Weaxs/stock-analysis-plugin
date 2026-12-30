#!/usr/bin/env python3
"""Market capability boundaries — tell agent what a given market supports.

Prevents agents from calling A-share-only tools on HK/US/JP/KR/TW and vice versa.
"""

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _stock_codes import detect_market
from _subproc import utf8_stdio

ALL_MARKETS = ["A", "HK", "US", "JP", "KR", "TW"]

# tool_name -> {markets: [supported markets], reason: str for unsupported}
TOOL_MATRIX = {
    "calculate_rotation_metrics": {"markets": ALL_MARKETS, "reason": None},
    "backtest_rotation_allocation": {"markets": ALL_MARKETS, "reason": None},
    "analyze_trend_strategy": {
        "markets": ["A", "HK", "US"],
        "reason": "Monthly trend strategy supports A/HK/US pools only",
    },
    # Explicit-input analytics; data acquisition retains each provider's market limits.
    "compare_stocks": {"markets": ALL_MARKETS, "reason": None},
    "analyze_disclosure_changes": {"markets": ALL_MARKETS, "reason": None},
    "analyze_portfolio_risk": {"markets": ALL_MARKETS, "reason": None},
    "plan_portfolio_rebalance": {"markets": ALL_MARKETS, "reason": None},
    "calculate_position_size": {"markets": ALL_MARKETS, "reason": None},
    "calculate_dcf_valuation": {"markets": ALL_MARKETS, "reason": None},
    "analyze_intraday_t0": {"markets": ["A"], "reason": "A-share session and sellable base position rules"},
    "analyze_event_study": {"markets": ALL_MARKETS, "reason": None},
    "validate_backtest": {"markets": ALL_MARKETS, "reason": None},
    "compare_analysis_snapshots": {"markets": ALL_MARKETS, "reason": None},
    "attribute_portfolio_return": {"markets": ALL_MARKETS, "reason": None},
    "analyze_portfolio_lookthrough": {"markets": ALL_MARKETS, "reason": None},
    "analyze_earnings_revisions": {"markets": ALL_MARKETS, "reason": None},
    "estimate_strategy_capacity": {"markets": ALL_MARKETS, "reason": None},
    "find_similar_periods": {"markets": ALL_MARKETS, "reason": None},
    "evaluate_factor": {"markets": ALL_MARKETS, "reason": None},
    "get_announcements": {
        "markets": ["A", "HK", "US"],
        "reason": "cninfo A-share / HKEXnews HK / SEC EDGAR US disclosures only",
    },
    "get_us_holdings": {"markets": ["US"], "reason": "SEC manager holdings or verified issuer-CUSIP reverse lookup"},
    "get_insider_trades": {"markets": ["US"], "reason": "SEC issuer Form 4 only"},
    "get_valuation_history": {"markets": ["A", "HK", "US"], "reason": "A/HK providers; US derived from SEC filings"},
    "get_index_valuation": {"markets": ["A"], "reason": "Chinese index valuation only"},
    "get_cds_index": {"markets": ["A", "US"], "reason": "Market-level CN onshore CDS indices / CDX-iTraxx only"},
    "get_macro_anchors": {"markets": ALL_MARKETS, "reason": None},
    "get_earnings_calendar": {
        "markets": ["A", "HK", "US", "JP"],
        "reason": "A-share disclosed calendar / HK/US/JP single-symbol provider schedule",
    },
    "get_shareholder_structure": {"markets": ["A", "HK"], "reason": "A-share shareholder reports / HK southbound only"},
    "get_etf_details": {"markets": ["A"], "reason": "A-share ETF portfolio/NAV/size only"},
    "get_dividends": {"markets": ALL_MARKETS, "reason": None},  # ranking mode stays A/HK only
    "get_kline": {"markets": ALL_MARKETS, "reason": None},
    "get_quote": {"markets": ALL_MARKETS, "reason": None},
    "get_news": {"markets": ALL_MARKETS, "reason": None},
    "get_financials": {"markets": ALL_MARKETS, "reason": None},
    "get_technical_analysis": {"markets": ALL_MARKETS, "reason": None},
    "analyze_pattern": {"markets": ALL_MARKETS, "reason": None},
    "get_market_indices": {"markets": ALL_MARKETS, "reason": None},
    "calculate_ma": {"markets": ALL_MARKETS, "reason": None},
    "get_volume_analysis": {"markets": ALL_MARKETS, "reason": None},
    "detect_anomaly": {"markets": ALL_MARKETS, "reason": None},
    "get_stock_info": {"markets": ALL_MARKETS, "reason": None},
    "resolve_stock_sectors": {"markets": ["A", "HK"], "reason": "A-share and HK only"},
    "detect_market_regime": {"markets": ALL_MARKETS, "reason": None},
    "get_market_review": {"markets": ["A", "HK", "US"], "reason": "review data coverage is CN/HK/US only"},
    # A-share only
    "get_capital_flow": {"markets": ["A"], "reason": "A-share only (akshare data)"},
    "get_chip_distribution": {"markets": ["A"], "reason": "A-share only"},
    "get_sector_rankings": {
        "markets": ["A", "HK", "US"],
        "reason": "A-share boards; HK TradingView/ETF proxies; US sector ETF proxies",
    },
    "get_sector_constituents": {"markets": ["A"], "reason": "A-share only"},
    "get_market_stats": {"markets": ["A", "HK", "US"], "reason": "full-market snapshot breadth; limits A-share only"},
    "get_fundamental_context": {"markets": ["A"], "reason": "A-share only"},
    "resolve_stock_name": {"markets": ["A", "HK", "US"], "reason": "A/HK/US name indexes only"},
    "get_limit_up_pool": {"markets": ["A"], "reason": "A-share only"},
    "get_dragon_tiger": {"markets": ["A"], "reason": "A-share only"},
    "get_hot_stocks": {"markets": ["A"], "reason": "A-share only"},
    "get_margin_trading": {"markets": ["A"], "reason": "A-share only"},
    "get_northbound_flow": {"markets": ["A"], "reason": "A-share only"},
    "get_social_sentiment": {
        "markets": ["A", "HK", "US"],
        "reason": "A-share uses Eastmoney/Xueqiu; HK/US require SENTIMENT_API_KEY",
    },
    "get_trending_sentiment": {
        "markets": ALL_MARKETS,
        "reason": None,
    },
    # search-based, market-agnostic
    "search_stock_news": {"markets": ALL_MARKETS, "reason": None},
    "search_comprehensive_intel": {"markets": ALL_MARKETS, "reason": None},
    "extract_article": {"markets": ALL_MARKETS, "reason": None},
    "screen_risk": {"markets": ["A", "HK", "US"], "reason": "A-share, HK, and US risk checks only"},
    # trading phase (session tables) + signal tracking (local JSONL store)
    "get_trading_phase": {"markets": ALL_MARKETS, "reason": None},
    "record_signal": {"markets": ALL_MARKETS, "reason": None},
    "evaluate_signals": {"markets": ALL_MARKETS, "reason": None},
    "get_signal_summary": {"markets": ALL_MARKETS, "reason": None},
    "evaluate_signal": {"markets": ALL_MARKETS, "reason": None},
    "run_backtest": {"markets": ALL_MARKETS, "reason": None},
    "screen_stocks": {"markets": ["A", "HK", "US"], "reason": "full-market snapshots exist for A/HK/US only"},
    "get_fund_quote": {"markets": ["A"], "reason": "mainland China open-end fund NAV only"},
    # symbol-driven workflows; per-tool market limits above still apply inside them
    "run_watchlist_analysis": {"markets": ALL_MARKETS, "reason": None},
    "build_watchlist_context": {"markets": ALL_MARKETS, "reason": None},
    "analyze_position_context": {"markets": ALL_MARKETS, "reason": None},
    "check_alert_rules": {"markets": ALL_MARKETS, "reason": None},
    "parse_stock_list": {"markets": ALL_MARKETS, "reason": None},
    "get_watchlist": {"markets": ALL_MARKETS, "reason": None},
    "check_trading_day": {"markets": ALL_MARKETS, "reason": None},
    "get_trading_days": {"markets": ALL_MARKETS, "reason": None},
    "get_review_history": {"markets": ["A", "HK", "US"], "reason": "market review archives cover CN/HK/US only"},
    # market-agnostic utilities
    "render_stock_report": {"markets": ALL_MARKETS, "reason": None},
    "render_market_report": {"markets": ["A", "HK", "US"], "reason": "market review reports cover CN/HK/US only"},
    "diagnose_data_sources": {"markets": ALL_MARKETS, "reason": None},
    "get_market_capabilities": {"markets": ALL_MARKETS, "reason": None},
}


def get_capabilities(market: str) -> dict:
    market = market.upper()
    supported = []
    unsupported = []
    for tool, spec in TOOL_MATRIX.items():
        if market in spec["markets"]:
            supported.append(tool)
        else:
            unsupported.append({"tool": tool, "reason": spec["reason"] or "not supported"})

    return {
        "meta": {
            "provider": "capabilities",
            "fetched_at": datetime.now(timezone.utc).isoformat(),
            "freshness": "static",
            "fallback_used": False,
            "warnings": [],
        },
        "market": market,
        "supported": supported,
        "unsupported": unsupported,
    }


def main():
    parser = argparse.ArgumentParser(description="Market capability boundaries")
    sub = parser.add_subparsers(dest="command")
    p = sub.add_parser("get")
    grp = p.add_mutually_exclusive_group(required=True)
    grp.add_argument("--market", type=str.upper, choices=ALL_MARKETS, help="Market code")
    grp.add_argument("--symbol", help="Stock symbol (auto-detects market)")
    args = parser.parse_args()

    if not args.command:
        parser.print_help()
        sys.exit(1)

    market = args.market or detect_market(args.symbol)
    result = get_capabilities(market)
    if args.symbol:
        result["symbol"] = args.symbol
    json.dump(result, sys.stdout, ensure_ascii=False, indent=2, default=str)
    print()


if __name__ == "__main__":
    utf8_stdio()
    main()
