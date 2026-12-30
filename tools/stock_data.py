#!/usr/bin/env python3
"""Stock market data fetcher for A-shares (akshare), HK and US (yfinance)."""

import argparse
import contextlib
import contextvars
import json
import math
import os
import re
import sys
import threading
import time
from datetime import timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
if __name__ in ("tools.stock_data", "__main__"):
    sys.modules.setdefault("stock_data", sys.modules[__name__])
elif __name__ == "stock_data":
    with contextlib.suppress(ImportError):
        import tools as _tools_pkg

        sys.modules.setdefault("tools.stock_data", sys.modules[__name__])
        if not hasattr(_tools_pkg, "stock_data"):
            _tools_pkg.stock_data = sys.modules["tools.stock_data"]
import _stock_providers as providers  # noqa: E402
import _stock_quotes as quotes  # noqa: E402
from _cache import DAY, WEEK, cached, cached_values  # noqa: E402
from _fund_data import cmd_fund_quote, fund_pingzhong_js  # noqa: E402, F401
from _stock_codes import (  # noqa: E402
    _A_PREFIXED_RE,
    _canonical_symbol,
    _cn_code,
    detect_market,
    is_a_share_listing,
    is_index_symbol,
    normalize_stock_code,
)
from _stock_codes import calc_limit_price as calc_limit_price  # noqa: E402

# Keep existing Python callers working as the CLI delegates to the individual modules.
from _stock_flows import (  # noqa: E402, F401
    _capital_flow_divergence,
    _capital_flow_efinance,
    cmd_capital_flow,
)
from _stock_indices import cmd_market_indices  # noqa: E402
from _stock_klines import (  # noqa: E402, F401
    _kline_alphavantage,
    _kline_count,
    _kline_finnhub,
    _kline_longbridge,
    _kline_sina,
    _kline_tencent,
    _kline_tushare,
    _kline_yfinance,
    cmd_kline,
    kline_a,
    kline_yf,
)
from _stock_market_stats import (  # noqa: E402
    _breadth_trade_date as _breadth_trade_date,
)
from _stock_market_stats import (  # noqa: E402
    _clist_symbol,
    cmd_market_stats,
)
from _stock_market_stats import (  # noqa: E402
    _market_stats_a as _market_stats_a,
)
from _stock_market_stats import (  # noqa: E402
    _market_stats_a_legu as _market_stats_a_legu,
)
from _stock_market_stats import (  # noqa: E402
    _market_stats_clist as _market_stats_clist,
)
from _stock_market_stats import (  # noqa: E402
    _market_stats_tradingview_hk as _market_stats_tradingview_hk,
)
from _stock_providers import (  # noqa: E402, F401
    _DATA_CACHE_DIR,
    _TV_HK_STOCK_FILTERS,
    _akshare_retry,
    _clean_row,
    _cn_indices_tencent,
    _cn_now,
    _disk_cache_get,
    _disk_cache_set,
    _eastmoney_data,
    _em_clist,
    _em_codetable,
    _em_datacenter,
    _em_ulist,
    _failover,
    _get_json,
    _kline_akshare,
    _kline_baostock,
    _kline_efinance,
    _parse_float,
    _sanitize,
    _sourced,
    _tencent_batch_fields,
    _tencent_raw,
    _to_baostock_code,
    _tradingview_scan,
    _tushare,
    _yf_hk_symbol,
    normalize_us_symbol,
)
from _stock_quotes import (  # noqa: E402, F401
    _hk_tencent_fields,
    _quote_alphavantage,
    _quote_eastmoney,
    _quote_finnhub,
    _quote_longbridge,
    _quote_sina,
    _quote_tencent,
    _quote_tushare,
    _quote_yfinance,
    _tencent_hk_factors,
    cmd_quote,
    hk_quote_factors,
    quote_a,
    quote_yf,
)
from _subproc import (  # noqa: E402
    error_message,
    finite_float,
    http_get,
    json_safe,
    run_tool,
    scrub_secrets,
    socket_timeout,
    utf8_stdio,
)

QUOTES_DEADLINE = 30  # dashboard/snapshot.ts allows the whole process 40 s
QUOTES_PREFETCH_DEADLINE = 8  # Bound prefetch inside the same total deadline so slow downloads stay isolated
QUOTES_MAX = 40
_BATCH_TIMED_OUT = False


def _batch(symbols_arg: str, one, label: str, *, deadline: float | None = None, before_slot=None) -> list | dict:
    """Run `one(symbol)` for several symbols in one process for the dsh dashboard; rows follow input order,
    a failure or a row still running at the deadline stays per row."""
    global _BATCH_TIMED_OUT
    _BATCH_TIMED_OUT = False
    symbols = [symbol.strip() for symbol in symbols_arg.split(",") if symbol.strip()]
    if not 0 < len(symbols) <= QUOTES_MAX:
        return {"error": f"{label}s takes 1-{QUOTES_MAX} comma-separated symbols"}
    rows = [{"error": f"{label} timed out"}] * len(symbols)
    workers = threading.BoundedSemaphore(8)

    def run(index, symbol):
        if before_slot is not None:
            before_slot(symbol)
        with workers:
            try:
                rows[index] = one(symbol)
            except Exception as e:
                rows[index] = {"error": error_message(e)}

    # Daemon threads: a provider that hangs past the deadline cannot keep the process (and every other row) alive.
    threads = [
        threading.Thread(target=contextvars.copy_context().run, args=(run, index, symbol), daemon=True)
        for index, symbol in enumerate(symbols)
    ]
    for thread in threads:
        thread.start()
    if deadline is None:
        deadline = time.monotonic() + QUOTES_DEADLINE
    for thread in threads:
        thread.join(max(0, deadline - time.monotonic()))
    if any(thread.is_alive() for thread in threads):
        _BATCH_TIMED_OUT = True
    return list(rows)


_DEFAULT_CMD_QUOTE = cmd_quote
_DEFAULT_QUOTE_TENCENT = quotes._quote_tencent


def cmd_quotes(args):
    global _BATCH_TIMED_OUT
    watchlist = getattr(args, "watchlist", False)
    deadline = time.monotonic() + QUOTES_DEADLINE
    prefetch_handle = None
    prefetch_thread = None
    before_slot = None
    if cmd_quote is _DEFAULT_CMD_QUOTE and quotes._quote_tencent is _DEFAULT_QUOTE_TENCENT:
        symbols = [symbol.strip() for symbol in args.symbols.split(",") if symbol.strip()]
        if 0 < len(symbols) <= QUOTES_MAX:
            a_symbols = {
                symbol
                for symbol in symbols
                if not re.fullmatch(r"TIAA\d{6}", symbol, re.IGNORECASE) and detect_market(symbol) == "A"
            }
            a_codes = list(dict.fromkeys(_cn_code(symbol) for symbol in symbols if symbol in a_symbols))
            if len(a_codes) >= 2:
                box: list = []
                done = threading.Event()
                prefetch_deadline = min(deadline, time.monotonic() + QUOTES_PREFETCH_DEADLINE)

                def _run_prefetch():
                    try:
                        with contextlib.suppress(Exception):
                            box.append(providers._tencent_batch_fields(a_codes))
                    finally:
                        done.set()

                def _resolve_prefetch():
                    remaining = prefetch_deadline - time.monotonic()
                    if remaining > 0:
                        done.wait(remaining)
                    return box[0] if box else None

                # Start prefetch asynchronously and wait before acquiring worker slots so non-A rows
                # never queue behind waiting A-share threads even when 8+ A-share symbols precede them.
                prefetch_thread = threading.Thread(target=_run_prefetch, daemon=True)
                prefetch_thread.start()
                prefetch_handle = (frozenset(a_codes), _resolve_prefetch)
                before_slot = lambda symbol: _resolve_prefetch() if symbol in a_symbols else None  # noqa: E731
    token = providers._TENCENT_PREFETCH.set(prefetch_handle)
    try:
        rows = _batch(
            args.symbols,
            lambda symbol: cmd_quote(argparse.Namespace(symbol=symbol, watchlist=watchlist)),
            "quote",
            deadline=deadline,
            before_slot=before_slot,
        )
        if prefetch_thread is not None and prefetch_thread.is_alive():
            _BATCH_TIMED_OUT = True
        return rows
    finally:
        providers._TENCENT_PREFETCH.reset(token)


def cmd_klines(args):
    if args.count <= 0:
        return {"error": "count must be a positive integer"}
    return _batch(
        args.symbols,
        lambda symbol: cmd_kline(argparse.Namespace(symbol=symbol, period="daily", count=args.count)),
        "kline",
    )


# --------------- news ---------------


def _news_search_intel_fallback(symbol: str) -> list:
    """Fallback: use search_intel to find news when primary sources fail."""
    data = run_tool("search_intel.py", ["search", f"{symbol} 最新消息"])
    if isinstance(data, dict):
        data = data.get("results", [])
    if isinstance(data, list):
        return [{"title": item.get("title", ""), "url": item.get("url", ""), "source": "search"} for item in data[:10]]
    return []


def cmd_news(args):
    market = detect_market(args.symbol)
    try:
        if market == "A":
            import akshare as ak

            df = providers._akshare_retry(ak.stock_news_em, symbol=args.symbol)
            if df is None or df.empty:
                raise ValueError("akshare news empty")
            col_map = {
                "新闻标题": "title",
                "发布时间": "datetime",
                "新闻来源": "source",
                "新闻链接": "url",
                "新闻内容": "content",
            }
            df = df.rename(columns=col_map)
            keep = [c for c in col_map.values() if c in df.columns]
            cutoff = providers._cn_now() - timedelta(days=args.days)
            df = df[keep]
            if "datetime" in df.columns:
                import pandas as pd

                df["datetime"] = pd.to_datetime(df["datetime"], errors="coerce")
                df = df[df["datetime"] >= cutoff]
            return [providers._clean_row(r) for r in df.head(20).to_dict("records")]
        else:
            import yfinance as yf

            t = yf.Ticker(providers._yf_hk_symbol(args.symbol))
            news = t.news
            if not news:
                raise ValueError("yfinance news empty")
            results = []
            for item in news[:20]:
                content = item.get("content") or item  # yfinance >= 0.2.50 nests fields under `content`
                results.append(
                    {
                        "title": content.get("title") or item.get("title", ""),
                        "publisher": (content.get("provider") or {}).get("displayName") or item.get("publisher", ""),
                        "url": (content.get("canonicalUrl") or {}).get("url") or item.get("link", ""),
                        "published": content.get("pubDate") or item.get("providerPublishTime", ""),
                        "type": content.get("contentType") or item.get("type", ""),
                    }
                )
            if not any(r["title"] for r in results):
                raise ValueError("yfinance news has no titles")
            return results
    except Exception:
        return _news_search_intel_fallback(args.symbol)


# --------------- financials (extracted to _stock_financials.py) ---------------

from _stock_financials import (  # noqa: E402, F401
    DCF_FIELDS,
    _analyst_consensus,
    _cached_frame,
    _dcf_inputs,
    _dividend_a_row,
    _fill_dcf_rows,
    _financials,
    _financials_a_frame,
    _financials_a_row,
    _financials_without_dcf,
    _quiet_yfinance,
    _yf_dcf_inputs,
    _yf_financial_periods,
    _yf_financial_symbol,
    _yf_info,
    cmd_financials,
    financials_a,
    financials_yf,
)

# --------------- market_snapshot ---------------

# The screener only scores stocks that can pass its filters, so every leg walks the market
# largest-cap first and stops at market_cap_min; the row cap bounds a loose (or zero) floor.
_SNAPSHOT_MAX_ROWS = 3000

# screener filter field → eastmoney xuangu (server-side A-share condition screener) column
_XUANGU_FILTER_COLUMNS = {
    "market_cap": "TOTAL_MARKET_CAP",
    "pe": "PE9",
    "pb": "PBNEWMRQ",
    "turnover_rate": "TURNOVERRATE",
    "change_pct": "CHANGE_RATE",
    "volume_ratio": "VOLUME_RATIO",
}
_XUANGU_COLUMNS = {
    "SECURITY_CODE": "symbol",
    "SECURITY_NAME_ABBR": "name",
    "NEW_PRICE": "price",
    "CHANGE_RATE": "change_pct",
    "VOLUME": "volume",
    "DEAL_AMOUNT": "turnover",
    "PE9": "pe",
    "PBNEWMRQ": "pb",
    "TOTAL_MARKET_CAP": "market_cap",
    "TURNOVERRATE": "turnover_rate",
    "VOLUME_RATIO": "volume_ratio",
}
_XUANGU_URL = "https://data.eastmoney.com/dataapi/xuangu/list"


def _xuangu_page(conditions: str, page: int, size: int) -> dict:
    params = {"st": "TOTAL_MARKET_CAP", "sr": -1, "ps": size, "p": page, "sty": ",".join(_XUANGU_COLUMNS)}
    body = providers._get_json(
        _XUANGU_URL, {**params, "filter": conditions, "source": "SELECT_SECURITIES", "client": "WEB"}
    )
    if not isinstance(body.get("result"), dict):
        raise ValueError("eastmoney screener unavailable")
    return body["result"]


def _snapshot_xuangu(filters: dict):
    """A-share candidates filtered server-side (PE9 is a TTM PE), largest market cap first."""
    conditions = ""
    for key, value in sorted(filters.items()):
        field, _, bound = key.rpartition("_")
        if field in _XUANGU_FILTER_COLUMNS and bound in ("min", "max"):
            conditions += f"({_XUANGU_FILTER_COLUMNS[field]}{'>=' if bound == 'min' else '<='}{value})"
    rows, page = [], 1
    while len(rows) < _SNAPSHOT_MAX_ROWS:
        result = _xuangu_page(conditions, page, 1000)
        for item in result.get("data") or []:
            rows.append(
                providers._clean_row({key: item.get(col) for col, key in _XUANGU_COLUMNS.items()} | {"pe_basis": "ttm"})
            )
        if not result.get("nextpage"):
            break
        page += 1
    total = None
    with contextlib.suppress(Exception):
        total = _xuangu_page("", 1, 1).get("count")
    return total, rows


def _snapshot_tencent(filters: dict):
    """Non-eastmoney A-share leg (issue #25): Tencent's board rank sorted by market cap."""
    floor = filters.get("market_cap_min") or 0
    rows, total, offset = [], None, 0
    highest_total = 0
    while offset < _SNAPSHOT_MAX_ROWS:
        count = min(200, _SNAPSHOT_MAX_ROWS - offset)
        params = {"_appver": "11.17.0", "board_code": "aStock", "sort_type": "marketValue", "direct": "down"}
        body = providers._get_json(
            "https://proxy.finance.qq.com/cgi/cgi-bin/rank/hs/getBoardRankList",
            {**params, "offset": offset, "count": count},
        )
        data = body.get("data")
        if body.get("code") not in (None, 0, "0") or not isinstance(data, dict):
            raise ValueError("Tencent rank page unavailable")
        ranked = data.get("rank_list")
        if not isinstance(ranked, list):
            raise ValueError("invalid Tencent rank page")
        page_total = data.get("total")
        if page_total is not None:
            total = page_total
            reported = providers._parse_float(total)
            if reported is not None and math.isfinite(reported):
                highest_total = max(highest_total, reported)
        ranked = ranked[:count]
        for item in ranked:
            cap = providers._parse_float(item.get("zsz"))  # 亿元
            if cap is None or not math.isfinite(cap):
                continue
            if cap * 1e8 < floor:
                return total, rows, "Tencent", False
            turnover = providers._parse_float(item.get("turnover"))  # 万元
            row = {
                "symbol": str(item.get("code", ""))[2:],
                "name": item.get("name"),
                "price": providers._parse_float(item.get("zxj")),
                "change_pct": providers._parse_float(item.get("zdf")),
                "volume": providers._parse_float(item.get("volume")),
                "turnover": turnover * 1e4 if turnover is not None else None,
                "pe": providers._parse_float(item.get("pe_ttm")),
                "pe_basis": "ttm",
                "pb": providers._parse_float(item.get("pn")),
                "market_cap": cap * 1e8,
                "turnover_rate": providers._parse_float(item.get("hsl")),
                "volume_ratio": providers._parse_float(item.get("lb")),
            }
            rows.append(providers._clean_row(row))
        offset += len(ranked)
        if len(ranked) < count:
            # A short final page is complete only if it does not contradict a reported total.
            if offset < highest_total:
                raise ValueError("Tencent rank page ended before the reported total")
            break
    if not rows:
        raise ValueError("Tencent rank returned no usable market caps")
    return total, rows, "Tencent", offset >= _SNAPSHOT_MAX_ROWS


# HK/US keep their historical column set: adding turnover_rate/volume_ratio (or US pb) would
# silently start applying A-share-tuned default filters to these markets.
_CLIST_SNAPSHOT_COLUMNS = {
    "HK": {"f12": "symbol", "f14": "name", "f2": "price", "f3": "change_pct", "f5": "volume", "f6": "turnover"}
    | {"f9": "pe", "f115": "pe_ttm", "f23": "pb", "f20": "market_cap", "f133": "dividend_yield"},
    "US": {"f12": "symbol", "f14": "name", "f2": "price", "f3": "change_pct", "f5": "volume", "f6": "turnover"}
    | {"f9": "pe", "f20": "market_cap"},
}


def _snapshot_clist(market: str, floor: float):
    columns = _CLIST_SNAPSHOT_COLUMNS[market]
    rows, total, page = [], 0, 1
    while len(rows) < _SNAPSHOT_MAX_ROWS:
        count, ranked = providers._em_clist(market, "f20", ",".join(columns), page=page)
        if market == "HK" and (not count or (page > 1 and count != total)):
            raise ValueError("invalid Eastmoney HK equity count")
        total = count
        for item in ranked:
            cap = providers._parse_float(item.get("f20"))
            if market == "HK" and (cap is None or not math.isfinite(cap)):
                continue
            if cap is None or cap < floor:
                return total, rows
            row = {key: providers._parse_float(item.get(col)) for col, key in columns.items()}
            row.update(symbol=_clist_symbol(market, item.get("f12")), name=item.get("f14"))
            pe_ttm = row.pop("pe_ttm", None)
            row["pe_basis"] = "unknown"
            if pe_ttm and math.isfinite(pe_ttm):
                row.update(pe=pe_ttm, pe_basis="ttm")
            rows.append(providers._clean_row(row))
        if len(ranked) < providers._EM_PAGE:
            if market == "HK" and (page - 1) * providers._EM_PAGE + len(ranked) < total:
                raise ValueError("incomplete Eastmoney HK equity page")
            break
        if market == "HK" and page * providers._EM_PAGE >= total:
            break
        page += 1
    if market == "HK" and not rows:
        raise ValueError("Eastmoney HK market caps unavailable")
    return total, rows


# Non-eastmoney HK/US leg: TradingView's public scanner.
_TV_BASE = ["name", "description", "close", "change", "volume", "Value.Traded", "price_earnings_ttm"]
_TV_SNAPSHOT_COLUMNS = {
    "HK": ("hongkong", [*_TV_BASE, "price_book_fq", "market_cap_basic", "dividends_yield_current"]),
    "US": ("america", [*_TV_BASE, "market_cap_basic"]),
}
_TV_KEYS = {"close": "price", "change": "change_pct", "Value.Traded": "turnover"}
_TV_KEYS |= {"price_earnings_ttm": "pe", "price_book_fq": "pb", "market_cap_basic": "market_cap"}
_TV_KEYS["dividends_yield_current"] = "dividend_yield"


def _snapshot_tradingview(market: str, floor: float):
    region, columns = _TV_SNAPSHOT_COLUMNS[market]
    filters = (
        providers._TV_HK_STOCK_FILTERS
        if market == "HK"
        else [providers._TV_STOCK_TYPE, {"left": "is_primary", "operation": "equal", "right": True}]
    )
    rows, total = [], None
    for offset in range(0, _SNAPSHOT_MAX_ROWS, 1000):
        body = {"columns": columns, "filter": filters, "range": [offset, offset + 1000]}
        body["sort"] = {"sortBy": "market_cap_basic", "sortOrder": "desc"}
        payload = providers._tradingview_scan(region, body)
        count, data = payload.get("totalCount"), payload.get("data") or []
        if market == "HK" and (not count or (offset and count != total)):
            raise ValueError("invalid TradingView HK equity count")
        total = count
        for item in data:
            values = dict(zip(columns, item.get("d") or []))
            cap = providers._parse_float(values.get("market_cap_basic"))
            if market == "HK" and (cap is None or not math.isfinite(cap)):
                continue
            if cap is None or cap < floor:
                return total, rows
            row = {_TV_KEYS.get(col, col): providers._parse_float(values.get(col)) for col in columns[2:]}
            row.update(symbol=_clist_symbol(market, values.get("name")), name=values.get("description"))
            rows.append(providers._clean_row(row | {"pe_basis": "ttm"}))
        if len(data) < 1000:
            if market == "HK" and offset + len(data) < total:
                raise ValueError("incomplete TradingView HK equity page")
            break
        if market == "HK" and offset + len(data) >= total:
            break
    if not rows:
        raise ValueError("tradingview scanner returned empty data")
    return total, rows


def _hkex_equity_symbols() -> list[str]:
    from io import BytesIO

    import pandas as pd

    url = "https://www.hkex.com.hk/eng/services/trading/securities/securitieslists/ListOfSecurities.xlsx"
    response = http_get(url, timeout=15)
    response.raise_for_status()
    columns = ["Stock Code", "Category", "Trading Currency"]
    sheet = pd.read_excel(BytesIO(response.content), header=2, usecols=columns, dtype=str)
    codes = sheet.loc[(sheet["Category"] == "Equity") & (sheet["Trading Currency"] == "HKD"), "Stock Code"]
    if codes.empty:
        raise ValueError("HKEX returned no usable equity codes")
    return sorted({_clist_symbol("HK", code) for code in codes})


def _snapshot_hk_tencent(floor: float):
    # The board ranks have different coverage. Use the exchange's main board and GEM listing file.
    symbols = cached("hkex-hkd-equity-symbols", DAY, _hkex_equity_symbols)
    quotes = _hk_tencent_fields(symbols)
    if not quotes:
        raise ValueError("Tencent returned no HK equity quotes")
    rows, has_cap = [], False
    for symbol, fields in quotes.items():
        fields += [""] * (46 - len(fields))
        cap = providers._parse_float(fields[45])
        if cap is None or not math.isfinite(cap):
            continue
        has_cap = True
        if cap * 1e8 < floor:
            continue
        row = providers._tencent_payload_row(fields, symbol)
        keys = ("symbol", "name", "price", "change_pct", "volume", "turnover", "market_cap")
        rows.append(
            providers._clean_row({key: row[key] for key in keys} | _tencent_hk_factors(fields) | {"pe_basis": "ttm"})
        )
    if not has_cap:
        raise ValueError("Tencent HK market caps unavailable")
    return len(symbols), sorted(rows, key=lambda row: row["market_cap"], reverse=True)


def _hk_snapshot_with_valuations(source, fetch, *args):
    total, rows = fetch(*args)
    priced = []
    for row in rows:
        if (row.get("price") or 0) > 0:
            priced.append(row)
        else:
            # Keep the scanned row count for pagination limits.
            row["price"] = None
    if not total or (rows and (not priced or any(all(row.get(key) is None for row in priced) for key in ("pe", "pb")))):
        raise ValueError("HK equity snapshot, prices or valuation columns unavailable")
    if len({row["symbol"] for row in rows}) != len(rows):
        raise ValueError("duplicate symbols in HK equity snapshot")
    return total, rows, source


def cmd_market_snapshot(args):
    """Screener input: the stocks at or above market_cap_min (largest first), never the whole market."""
    market = args.market.upper()
    try:
        filters = json.loads(getattr(args, "filters", None) or "{}")
        if not isinstance(filters, dict):
            return {"error": "filters must be a JSON object"}
        floor = filters.get("market_cap_min") or 0
        if market == "A":
            legs = [("eastmoney", lambda: _snapshot_xuangu(filters)), ("tencent", lambda: _snapshot_tencent(filters))]
        elif market == "HK":
            legs = [
                ("eastmoney", lambda: _hk_snapshot_with_valuations("Eastmoney", _snapshot_clist, market, floor)),
                (
                    "tradingview",
                    lambda: _hk_snapshot_with_valuations("TradingView", _snapshot_tradingview, market, floor),
                ),
                ("tencent", lambda: _hk_snapshot_with_valuations("Tencent", _snapshot_hk_tencent, floor)),
            ]
        elif market in _CLIST_SNAPSHOT_COLUMNS:
            legs = [
                ("eastmoney", lambda: _snapshot_clist(market, floor)),
                ("tradingview", lambda: _snapshot_tradingview(market, floor)),
            ]
        else:
            return {"error": f"Unknown market: {market}"}
        with socket_timeout(25):
            total, rows, *metadata = providers._failover(legs, label=f"snapshot_{market.lower()}")
        result = {"market": market, "total_stocks": total, "rows": rows[:_SNAPSHOT_MAX_ROWS]}
        if metadata:
            result["source"] = metadata[0]
        if len(rows) >= _SNAPSHOT_MAX_ROWS or (len(metadata) > 1 and metadata[1]):
            result["truncated"] = True
        return result
    except Exception as e:
        return {"error": f"{market} snapshot unavailable: {error_message(e)}"}


# --------------- sector_rankings ---------------


def _sector_rankings_efinance() -> list:
    """Fallback: fetch industry board rankings via efinance (raw rows; sorting and
    top/direction are applied uniformly by cmd_sector_rankings after the failover)."""
    import efinance as ef
    import pandas as pd

    df = ef.stock.get_realtime_quotes(fs=ef.stock.get_belong_board("行业板块"))
    if df is None or df.empty:
        raise ValueError("efinance sector data unavailable")
    col_map = {
        "股票名称": "name",
        "股票代码": "code",
        "涨跌幅": "change_pct",
        "成交量": "volume",
        "成交额": "turnover",
    }
    df = df.rename(columns=col_map)
    keep = [c for c in col_map.values() if c in df.columns]
    df = df[keep]
    if "change_pct" in df.columns:
        df["change_pct"] = pd.to_numeric(df["change_pct"], errors="coerce")
    return [providers._clean_row(r) for r in df.to_dict("records")]


def _sector_rankings_em(board_type: str) -> list:
    """Eastmoney board rankings (industry or concept) via akshare."""
    import akshare as ak
    import pandas as pd

    fetch = ak.stock_board_industry_name_em if board_type == "industry" else ak.stock_board_concept_name_em
    df = providers._akshare_retry(fetch)
    if df is None or df.empty:
        raise ValueError("eastmoney sector data unavailable")
    col_map = {
        "板块名称": "name",
        "板块代码": "code",
        "最新价": "price",
        "涨跌幅": "change_pct",
        "成交量": "volume",
        "成交额": "turnover",
        "换手率": "turnover_rate",
        "总市值": "market_cap",
        "上涨家数": "up_count",
        "下跌家数": "down_count",
        "领涨股票": "leading_stock",
        # industry boards name the column 领涨涨跌幅, concept boards 领涨股票-涨跌幅
        "领涨涨跌幅": "leading_change_pct",
        "领涨股票-涨跌幅": "leading_change_pct",
    }
    df = df.rename(columns=col_map)
    keep = list(dict.fromkeys(c for c in col_map.values() if c in df.columns))
    df = df[keep]
    if "change_pct" in df.columns:
        df["change_pct"] = pd.to_numeric(df["change_pct"], errors="coerce")
    return [providers._clean_row(r) for r in df.to_dict("records")]


def _sector_rankings_ths() -> list:
    """THS industry board rankings via akshare stock_board_industry_summary_ths.

    There is no THS *concept* rankings table in this akshare version:
    stock_board_concept_name_ths returns only name/code columns and
    stock_board_concept_summary_ths is a concept timeline (日期/驱动事件), so the
    concept chain falls back to sina instead."""
    import akshare as ak

    df = providers._akshare_retry(ak.stock_board_industry_summary_ths)
    if df is None or df.empty:
        raise ValueError("ths sector data unavailable")
    col_map = {
        "板块": "name",
        "涨跌幅": "change_pct",
        "总成交量": "volume",
        "总成交额": "turnover",
        "净流入": "net_inflow",
        "上涨家数": "up_count",
        "下跌家数": "down_count",
        "领涨股": "leading_stock",
        "领涨股-最新价": "leading_price",
        "领涨股-涨跌幅": "leading_change_pct",
    }
    df = df.rename(columns=col_map)
    keep = [c for c in col_map.values() if c in df.columns]
    return [providers._clean_row(r) for r in df[keep].to_dict("records")]


def _sector_rankings_sina(indicator: str) -> list:
    """Sina board rankings via akshare stock_sector_spot (概念/行业/...).

    Sina has no 上涨家数/下跌家数 — only 公司家数 (stock_count); the leading stock
    rides along in the same row (股票名称/个股-涨跌幅/个股-当前价)."""
    import akshare as ak

    df = providers._akshare_retry(ak.stock_sector_spot, indicator=indicator)
    if df is None or df.empty:
        raise ValueError(f"sina sector data unavailable (indicator={indicator})")
    col_map = {
        "板块": "name",
        "公司家数": "stock_count",
        "涨跌额": "change",
        "涨跌幅": "change_pct",
        "总成交量": "volume",
        "总成交额": "turnover",
        "股票名称": "leading_stock",
        "个股-涨跌幅": "leading_change_pct",
        "个股-当前价": "leading_price",
    }
    df = df.rename(columns=col_map)
    keep = [c for c in col_map.values() if c in df.columns]
    return [providers._clean_row(r) for r in df[keep].to_dict("records")]


US_SECTOR_ETFS = {
    "XLK": "Technology",
    "XLF": "Financials",
    "XLV": "Health Care",
    "XLY": "Consumer Discretionary",
    "XLP": "Consumer Staples",
    "XLE": "Energy",
    "XLI": "Industrials",
    "XLB": "Materials",
    "XLU": "Utilities",
    "XLRE": "Real Estate",
    "XLC": "Communication Services",
}


HK_SECTOR_ETFS = {
    "3033.HK": "Hang Seng TECH",
    "2800.HK": "Broad Hong Kong (HSI)",
    "2828.HK": "China Enterprises (HSCEI)",
    "3110.HK": "High Dividend",
    "3069.HK": "Biotech & Healthcare",
    "3191.HK": "Semiconductors",
    "2807.HK": "Robotics & AI",
    "2809.HK": "Clean Energy",
}


def _sector_rankings_hk_tradingview() -> list:
    """Aggregate HK market sectors from top HKEX equities via TradingView scanner."""
    columns = ["name", "description", "sector", "change", "market_cap_basic", "Value.Traded"]
    body = {
        "columns": columns,
        "filter": providers._TV_HK_STOCK_FILTERS,
        "sort": {"sortBy": "market_cap_basic", "sortOrder": "desc"},
        "range": [0, 500],
    }
    payload = providers._tradingview_scan("hongkong", body)
    data = payload.get("data") or []
    buckets: dict[str, dict] = {}
    for item in data:
        vals = dict(zip(columns, item.get("d") or []))
        sector = vals.get("sector")
        change = providers._parse_float(vals.get("change"))
        cap = providers._parse_float(vals.get("market_cap_basic"))
        turnover = providers._parse_float(vals.get("Value.Traded")) or 0.0
        if not sector or change is None or not math.isfinite(change):
            continue
        weight = cap if (cap is not None and math.isfinite(cap) and cap > 0) else 1.0
        b = buckets.setdefault(
            str(sector),
            {"weighted_sum": 0.0, "weight_total": 0.0, "count": 0, "up": 0, "down": 0, "turnover": 0.0, "leader": None},
        )
        b["weighted_sum"] += change * weight
        b["weight_total"] += weight
        b["count"] += 1
        if change > 0:
            b["up"] += 1
        elif change < 0:
            b["down"] += 1
        b["turnover"] += turnover
        stock_label = vals.get("description") or _clist_symbol("HK", vals.get("name"))
        if b["leader"] is None or change > b["leader"][1]:
            b["leader"] = (stock_label, change)
    rows = []
    for name, b in buckets.items():
        if b["weight_total"] <= 0:
            continue
        row = {
            "name": name,
            "change_pct": round(b["weighted_sum"] / b["weight_total"], 4),
            "stock_count": b["count"],
            "up_count": b["up"],
            "down_count": b["down"],
            "turnover": round(b["turnover"], 2),
        }
        if b["leader"]:
            row["leading_stock"] = b["leader"][0]
            row["leading_change_pct"] = round(b["leader"][1], 4)
        rows.append(row)
    if not rows:
        raise ValueError("TradingView HK sector aggregation returned empty data")
    return rows


def _sector_rankings_hk_etf() -> list:
    """Fallback HK sector/theme proxies from HK-listed ETFs' last two daily closes."""
    import yfinance as yf

    closes = yf.download(list(HK_SECTOR_ETFS), period="10d", auto_adjust=False, progress=False)["Close"]
    rows = []
    for symbol, name in HK_SECTOR_ETFS.items():
        series = closes[symbol].dropna() if symbol in closes else []
        if len(series) < 2:
            continue
        rows.append(
            {
                "name": name,
                "etf": symbol,
                "close": round(float(series.iloc[-1]), 4),
                "change_pct": round(float(series.iloc[-1] / series.iloc[-2] - 1) * 100, 4),
                "as_of": str(series.index[-1])[:10],
                "proxy": "HK Sector ETF",
            }
        )
    if not rows:
        raise ValueError("HK sector ETF quotes unavailable")
    return rows


def _sector_rankings_us() -> list:
    """S&P 500 sector proxies from the SPDR Select Sector ETFs' last two daily closes."""
    import yfinance as yf

    closes = yf.download(list(US_SECTOR_ETFS), period="10d", auto_adjust=False, progress=False)["Close"]
    rows = []
    for symbol, name in US_SECTOR_ETFS.items():
        series = closes[symbol].dropna() if symbol in closes else []
        if len(series) < 2:
            continue
        rows.append(
            {
                "name": name,
                "etf": symbol,
                "close": round(float(series.iloc[-1]), 4),
                "change_pct": round(float(series.iloc[-1] / series.iloc[-2] - 1) * 100, 4),
                "as_of": str(series.index[-1])[:10],
            }
        )
    if not rows:
        raise ValueError("US sector ETF quotes unavailable")
    return rows


def cmd_sector_rankings(args):
    board_type = getattr(args, "board_type", "industry")
    direction = getattr(args, "direction", "top")
    market = getattr(args, "market", "A")
    if market in ("US", "HK") and board_type != "industry":
        return {"error": f"{market} sector rankings support board_type=industry only"}
    if market == "US":
        sources = [providers._sourced("yfinance", _sector_rankings_us)]
        label = "sector_rankings_us:industry"
    elif market == "HK":
        sources = [
            providers._sourced("tradingview", _sector_rankings_hk_tradingview),
            providers._sourced("yfinance", _sector_rankings_hk_etf),
        ]
        label = "sector_rankings_hk:industry"
    else:
        sources = [providers._sourced("eastmoney", lambda: _sector_rankings_em(board_type))]
        if board_type == "industry":
            # efinance has no concept boards — it stays an industry-only leg
            sources += [
                providers._sourced("ths", _sector_rankings_ths),
                providers._sourced("efinance", _sector_rankings_efinance),
            ]
        else:
            sources.append(providers._sourced("sina", lambda: _sector_rankings_sina("概念")))
        label = f"sector_rankings:{board_type}"
    try:

        def fetch_rows():
            fetched = providers._failover(sources, label=label, evidence=True)
            if not fetched:
                raise ValueError(f"no {board_type} board rankings data")
            return fetched

        rows = [dict(r) for r in cached(f"sector-rankings:v1:{market}:{board_type}", 30, fetch_rows)]
    except Exception as e:
        return {"error": error_message(e)}
    for r in rows:
        r["board_type"] = board_type
        if market == "US":
            r.update(market="US", proxy="SPDR Select Sector ETF")
        elif market == "HK":
            r.setdefault("market", "HK")
            r.setdefault("proxy", "TradingView HK Sector Aggregate")

    def _pct(row, default):
        v = row.get("change_pct")
        return v if isinstance(v, (int, float)) else default

    if direction == "bottom":
        return sorted(rows, key=lambda r: _pct(r, float("inf")))[: args.top]
    if direction == "both":
        return {
            "top": sorted(rows, key=lambda r: _pct(r, float("-inf")), reverse=True)[: args.top],
            "bottom": sorted(rows, key=lambda r: _pct(r, float("inf")))[: args.top],
        }
    return sorted(rows, key=lambda r: _pct(r, float("-inf")), reverse=True)[: args.top]


# --------------- sector constituents / stock sectors (issue #18) ---------------


def _fuzzy_match_sector(query: str, candidates: list):
    """Resolve a possibly-partial sector name. Priority: exact match > the unique
    candidate containing the query. The query is normalized first (whitespace
    stripped, trailing 板块/行业/概念 suffix dropped) so 情报 phrasing like
    「创新药板块」 hits the board 创新药. The reverse direction (candidate inside
    the query) is deliberately not tried — it would absorb inputs like 创新药ETF
    into the 创新药 board. Ambiguous or no match returns None."""
    if query in candidates:
        return query
    q = re.sub(r"\s+", "", query)
    for suffix in ("板块", "行业", "概念"):
        if q.endswith(suffix):
            q = q[: -len(suffix)]
    if not q:
        return None
    if q in candidates:
        return q
    matches = [c for c in candidates if q in c]
    return matches[0] if len(matches) == 1 else None


def _constituent_rows(df) -> list:
    col_map = {"代码": "code", "名称": "name"}
    df = df.rename(columns=col_map)
    keep = [c for c in col_map.values() if c in df.columns]
    return [providers._clean_row(r) for r in df[keep].to_dict("records")]


def _constituents_em(sector: str, board_kind: str) -> dict:
    """Eastmoney industry/concept board constituents via akshare, fuzzy-resolved."""
    import akshare as ak

    cons_fn = ak.stock_board_industry_cons_em if board_kind == "industry" else ak.stock_board_concept_cons_em
    kind = "行业" if board_kind == "industry" else "概念"
    # Search the board by name (one request) instead of paging the whole board list (~5s per kind).
    keyword = re.sub(r"(板块|行业|概念)$", "", re.sub(r"\s+", "", sector)) or sector
    boards = {
        str(r.get("shortName")): str(r.get("code"))
        for r in providers._akshare_retry(_em_codetable, keyword, 50)
        if r.get("market") == 90 and r.get("securityTypeName") == kind and str(r.get("code", "")).startswith("BK")
    }
    exact = _fuzzy_match_sector(sector, list(boards))
    if not exact:
        raise ValueError(f"no eastmoney {board_kind} board matching '{sector}'")
    # A BK code also skips akshare's own name→code lookup, which pages the whole board list again.
    df = providers._akshare_retry(cons_fn, symbol=boards[exact])
    if df is None or df.empty:
        raise ValueError(f"eastmoney {board_kind} board '{exact}' returned no constituents")
    constituents = _constituent_rows(df)
    return {
        "sector": exact,
        "board_type": board_kind,
        "source": "eastmoney",
        "constituents": constituents,
        "count": len(constituents),
    }


# Sina (indicator, board_type) pairs to search per board_type, tried in order — the
# first fuzzy hit wins. 概念 carries concept boards (e.g. 白酒概念) and 地域 regional
# ones, so a sina fallback restricted to 新浪行业 missed them entirely (issue #18 smoke test).
_SINA_SECTOR_INDICATORS = {
    "industry": [("新浪行业", "industry"), ("行业", "industry")],
    "concept": [("概念", "concept")],
    "auto": [("新浪行业", "industry"), ("行业", "industry"), ("概念", "concept"), ("地域", "region")],
}


def _constituents_sina_indicator(sector: str, indicator: str, board_type: str) -> dict:
    """One sina indicator query: fuzzy-match the sector in the spot list, then fetch
    constituents. Raises on any failure so _failover moves to the next indicator."""
    import akshare as ak

    spot = providers._akshare_retry(ak.stock_sector_spot, indicator=indicator)
    if spot is None or spot.empty or "label" not in spot.columns:
        raise ValueError(f"sina sector list unavailable (indicator={indicator})")
    name_col = "板块" if "板块" in spot.columns else "label"
    exact = _fuzzy_match_sector(sector, [str(n) for n in spot[name_col].tolist()])
    if not exact:
        raise ValueError(f"no sina board matching '{sector}' (indicator={indicator})")
    label = str(spot.loc[spot[name_col] == exact, "label"].iloc[0])
    df = providers._akshare_retry(ak.stock_sector_detail, sector=label)
    if df is None or df.empty:
        raise ValueError(f"sina board '{exact}' returned no constituents")
    constituents = _constituent_rows(df)
    return {
        "sector": exact,
        "board_type": board_type,
        "source": "sina",
        "constituents": constituents,
        "count": len(constituents),
    }


def _constituents_sina(sector: str, board_type: str = "auto") -> dict:
    """Sina board constituents as fallback, fuzzy-resolved via the spot list(s)
    selected by board_type; the first indicator with a fuzzy hit wins."""
    indicators = _SINA_SECTOR_INDICATORS.get(board_type, _SINA_SECTOR_INDICATORS["auto"])
    sources = [(ind, lambda ind=ind, bt=bt: _constituents_sina_indicator(sector, ind, bt)) for ind, bt in indicators]
    return providers._failover(sources, label=f"sina:{sector}")


def sector_constituents_a(sector: str, board_type: str = "auto") -> dict:
    """A-share sector → constituents with failover: eastmoney industry/concept → sina."""
    sources = []
    if board_type in ("industry", "auto"):
        sources.append(("eastmoney_industry", lambda: _constituents_em(sector, "industry")))
    if board_type in ("concept", "auto"):
        sources.append(("eastmoney_concept", lambda: _constituents_em(sector, "concept")))
    sources.append(("sina", lambda: _constituents_sina(sector, board_type)))
    return providers._failover(sources, label=f"sector_constituents:{sector}")


def cmd_sector_constituents(args):
    return cached(
        f"sector-constituents:{args.sector.strip()}:{args.board_type}", WEEK, lambda: _sector_constituents(args)
    )


def _sector_constituents(args):
    # argparse 保证属性存在；空串仍可传入
    sector = args.sector.strip()
    if not sector:
        return {"error": "sector name required"}
    try:
        return sector_constituents_a(sector, args.board_type)
    except Exception as e:
        return {"error": error_message(e)}


def _board_entry(name, source: str, board_type: str) -> dict:
    """One stock→board membership record; keeps the {name, source, board_type}
    shape in one place instead of hand-building it per source."""
    return {"name": str(name), "source": source, "board_type": board_type}


class _DataMiss(ValueError):
    """Per-symbol data miss: the provider answered but doesn't cover this code
    (empty DataFrame / no industry field for an ETF/BSE/uncovered symbol). Never an
    outage — resolve_stock_sectors' negative cache must not mark the leg down."""


def _require_industry(value, source: str) -> str:
    """Unwrap a provider's industry field into a real name. pandas NaN is truthy —
    only a non-empty string counts; a missing one is a _DataMiss, not an outage."""
    if not (isinstance(value, str) and value):
        raise _DataMiss(f"{source} has no industry")
    return value


def _stock_boards_em(symbol: str, info_map=None) -> list:
    """A-share industry board from eastmoney individual info. Pass an already-fetched
    info_map (item → value) to reuse it instead of hitting the network again."""
    if info_map is None:
        import akshare as ak

        df = providers._akshare_retry(ak.stock_individual_info_em, symbol=symbol)
        if df is None or df.empty:
            raise _DataMiss("eastmoney individual info unavailable")
        info_map = {row.iloc[0]: row.iloc[1] for _, row in df.iterrows()}
    industry = _require_industry(info_map.get("行业"), "eastmoney individual info")
    return [_board_entry(industry, "eastmoney", "industry")]


def _stock_boards_efinance(symbol: str) -> list:
    """A-share concept/membership boards from efinance."""
    import efinance as ef

    df = ef.stock.get_belong_board(symbol)
    if df is None or df.empty or "板块名称" not in df.columns:
        raise _DataMiss("efinance belong-board unavailable")
    # pandas NaN is truthy and str(nan) == "nan" — drop non-string names or they
    # would pollute the dedup in resolve_stock_sectors as a bogus "nan" board
    return [
        _board_entry(name, "efinance", "concept") for name in df["板块名称"].tolist() if isinstance(name, str) and name
    ]


def _xq_symbol(symbol: str) -> str:
    """Xueqiu codes are exchange-prefixed: 600519 → SH600519, 000858 → SZ000858."""
    if symbol.startswith(("4", "8", "92")):
        return f"BJ{symbol}"
    return f"SH{symbol}" if symbol.startswith(("5", "6", "9")) else f"SZ{symbol}"


def _stock_boards_xueqiu(symbol: str) -> list:
    """A-share industry board from the Xueqiu F10 company profile — the non-eastmoney
    fallback. Returns [] (source skipped) unless XUEQIU_TOKEN is set: akshare's
    built-in xq_a_token is stale (xueqiu answers 400016), so a user token is required."""
    import os

    token = os.environ.get("XUEQIU_TOKEN", "")
    if not token:
        return []
    import akshare as ak

    df = providers._akshare_retry(ak.stock_individual_basic_info_xq, symbol=_xq_symbol(symbol), token=token)
    if df is None or df.empty:
        raise _DataMiss("xueqiu basic info unavailable")
    info_map = {row.iloc[0]: row.iloc[1] for _, row in df.iterrows()}
    # affiliate_industry is a nested dict: {'ind_code': 'BK0025', 'ind_name': '汽车整车'}
    industry = info_map.get("affiliate_industry")
    name = _require_industry(industry.get("ind_name") if isinstance(industry, dict) else None, "xueqiu basic info")
    return [_board_entry(name, "xueqiu", "industry")]


def _stock_boards_cninfo(symbol: str) -> list:
    """A-share industry from cninfo (官方披露站) via akshare stock_profile_cninfo —
    the token-free, non-eastmoney active leg (issue #35). Runs only as the
    last-resort fallback: its industry naming follows the CSRC classification
    (酒、饮料和精制茶制造业), not eastmoney board names (酿酒行业), so its entries
    don't resolve against eastmoney/sina board lists downstream."""
    import akshare as ak

    bare = symbol[2:] if _A_PREFIXED_RE.fullmatch(symbol) else symbol
    df = providers._akshare_retry(ak.stock_profile_cninfo, symbol=bare)
    if df is None or df.empty or "所属行业" not in df.columns:
        raise _DataMiss("cninfo profile unavailable")
    industry = _require_industry(df.iloc[0].get("所属行业"), "cninfo profile")
    return [_board_entry(industry, "cninfo", "industry")]


def _stock_boards_from_cache(symbol: str) -> list:
    """Reverse lookup against the get_sector_constituents disk cache — the honest
    fallback when eastmoney blocks the caller's IP and xueqiu has no token (the two
    live A-share sources are both eastmoney-flavored). Reads the week-lived get_sector_constituents
    entries and returns one entry per cached sector containing the symbol. Cold cache → [];
    expired or malformed entries are skipped."""
    boards = []
    for data in cached_values("sector-constituents", WEEK):
        if not isinstance(data, dict):
            continue
        sector = data.get("sector")
        if not sector:
            continue
        for row in data.get("constituents") or []:
            if isinstance(row, dict) and str(row.get("code")) == symbol:
                board = _board_entry(sector, "cache", data.get("board_type", ""))
                if board not in boards:
                    boards.append(board)
                break
    return boards


def _stock_sectors_hk(symbol: str) -> list:
    """HK stock GICS sector/industry from yfinance (English names). Retries ride on
    _akshare_retry — despite the name it is a generic fn(*args, retries=2, delay=1) wrapper."""
    import yfinance as yf

    # 5-digit inputs like 01801.HK 404 on Yahoo — normalize; the caller keeps the
    # user's original symbol for the result payload.
    yf_symbol = providers._yf_hk_symbol(symbol)
    info = providers._akshare_retry(lambda: yf.Ticker(yf_symbol).info) or {}
    sectors = [_board_entry(info[key], "yfinance", "gics") for key in ("sector", "industry") if info.get(key)]
    if not sectors:
        raise ValueError(f"no sector info for {symbol}")
    return sectors


# A failed A-share resolve leg is skipped for this long on subsequent calls
# (issue #35): the motivating failure mode — regional blocking of eastmoney — is
# chronic, while a 1h TTL keeps a transient blip from degrading the merged result
# for the whole day. An expired marker costs one retried attempt (self-healing).
_RESOLVE_DOWN_TTL = 3600


def _resolve_leg_down(name: str) -> bool:
    """True while leg `name`'s failure marker is fresh. The marker stores a plain
    timestamp — the effective TTL above is shorter than the 24h file lifetime that
    _disk_cache_get enforces on the private state cache dir."""
    ts = providers._disk_cache_get(f"resolve-down-{name}")
    return isinstance(ts, (int, float)) and time.time() - ts < _RESOLVE_DOWN_TTL


def resolve_stock_sectors(symbol: str, info_map=None) -> dict:
    if is_index_symbol(symbol):
        return {"symbol": symbol, "error": "Sector membership requires a stock symbol"}
    # info_map only saves the em leg's fetch on a miss; the result is the same, so share the cache.
    code = _canonical_symbol(symbol)
    result = cached(f"stock-sectors:{code}", WEEK, lambda: _resolve_stock_sectors(code, info_map))
    return {**result, "symbol": symbol}


def _resolve_stock_sectors(symbol: str, info_map=None) -> dict:
    """Reverse map: stock → boards it belongs to (A/HK). Sources are merged (a single
    source failing is not fatal — the others' boards are still returned) rather than
    first-hit failover: each source covers a different flavor (industry vs concept).
    An already-fetched eastmoney info_map is reused for the em source instead of
    re-fetching; that leg then needs no network and bypasses the failure cache.

    A-share legs are socket-timeout-bounded and negative-cached per leg (issue #35):
    on an eastmoney-blackholed host the first call pays each dead leg's bounded
    timeout once, later calls skip them until the marker expires. The cninfo leg
    runs only when every other active leg came up empty — its CSRC industry names
    don't resolve against eastmoney/sina board lists, so it is a fallback, not an
    always-on flavor."""
    market = detect_market(symbol)
    result = {"symbol": symbol, "market": market}
    if market == "A":
        sources = [
            ("eastmoney", lambda: _stock_boards_em(symbol, info_map)),
            ("efinance", lambda: _stock_boards_efinance(symbol)),
            ("xueqiu", lambda: _stock_boards_xueqiu(symbol)),
            ("cache", lambda: _stock_boards_from_cache(symbol)),
        ]
    elif market == "HK":
        sources = [("yfinance", lambda: _stock_sectors_hk(symbol))]
    else:
        result["error"] = f"resolve_stock_sectors only supports A-share and HK stocks, got market {market}"
        return result
    sectors, errors = [], []

    def run_legs(legs, negative_cache: bool):
        for name, fn in legs:
            # em with an info_map in hand is a pure dict lookup — never skip it, and
            # a lookup miss must not mark a network leg down
            offline_em = name == "eastmoney" and info_map is not None
            if negative_cache and not offline_em and _resolve_leg_down(name):
                errors.append(f"{name}: skipped (failed within {_RESOLVE_DOWN_TTL}s)")
                continue
            try:
                sectors.extend(fn() or [])
                if negative_cache and not offline_em:
                    providers._disk_cache_set(f"resolve-down-{name}", 0)  # success clears the marker
            except _DataMiss as e:
                # per-symbol miss (provider answered but doesn't cover this code) —
                # not an outage: never poison the leg for every other symbol
                errors.append(f"{name}: {type(e).__name__}: {scrub_secrets(str(e))}")
            except Exception as e:
                errors.append(f"{name}: {type(e).__name__}: {scrub_secrets(str(e))}")
                if negative_cache and not offline_em:
                    providers._disk_cache_set(f"resolve-down-{name}", time.time())

    if market == "A":
        # akshare/efinance leave requests timeout-less — on a blackholed network a leg
        # hangs until the kernel TCP timeout; the chain-wide socket bound
        # (socket_timeout) gives every leg its turn within the caller's budget.
        with socket_timeout(25):
            run_legs(sources, negative_cache=True)
            # cninfo last: the token-free non-eastmoney active fallback (issue #35),
            # tried only when everything above yielded nothing
            if not sectors:
                run_legs([("cninfo", lambda: _stock_boards_cninfo(symbol))], negative_cache=True)
    else:
        run_legs(sources, negative_cache=False)
    seen = set()
    deduped = []
    for s in sectors:
        if s["name"] not in seen:
            seen.add(s["name"])
            deduped.append(s)
    if not deduped:
        error = "; ".join(errors) or "no sector data"
        if market == "A":
            # em/efinance are both eastmoney-flavored and xueqiu is usually untokened,
            # so an all-empty A-share result almost always means eastmoney blocked us.
            error += "; 东财/cninfo 均不可用且缓存为空，可先跑 get_sector_constituents 预热或设置 XUEQIU_TOKEN"
        result["error"] = error
        return result
    result["sectors"] = deduped
    if errors:
        result["warnings"] = errors
    return result


# --------------- stock_info ---------------


def cmd_stock_info(args):
    if is_index_symbol(args.symbol):
        return {"error": "Stock information requires a stock symbol"}
    market = detect_market(args.symbol)
    try:
        if market == "A":
            import akshare as ak

            result = {"symbol": args.symbol, "market": "A"}
            symbol = _canonical_symbol(args.symbol)
            is_etf = normalize_stock_code(args.symbol)["is_etf"]
            if is_etf:
                result["is_etf"] = True
            info_map = None
            try:
                df = _cached_frame(
                    f"a-basic-info:{symbol}",
                    lambda: providers._akshare_retry(ak.stock_individual_info_em, symbol=symbol),
                )
                if df is not None and not df.empty:
                    info_map = {}
                    for _, row in df.iterrows():
                        info_map[row.iloc[0]] = row.iloc[1]
                    result["name"] = info_map.get("股票简称")
                    result["industry"] = info_map.get("行业")
                    listing_date = providers._sanitize(info_map.get("上市时间"))
                    result["listing_date"] = str(listing_date) if listing_date is not None else ""
                    result["total_shares"] = info_map.get("总股本")
                    result["float_shares"] = info_map.get("流通股")
                    result["total_market_cap"] = info_map.get("总市值")
                    result["float_market_cap"] = info_map.get("流通市值")
                else:
                    result.setdefault("warnings", []).append("basic information unavailable")
            except Exception:
                result.setdefault("warnings", []).append("basic information unavailable")
            try:
                # boards 复用 resolve_stock_sectors；info_map 透传避免东财二次拉取
                resolved = resolve_stock_sectors(args.symbol, info_map=info_map)
                boards = [s["name"] for s in resolved.get("sectors", [])]
                if boards:
                    result["boards"] = boards[:10]
                if resolved.get("error") or resolved.get("warnings"):
                    result.setdefault("warnings", []).append("sector mapping incomplete")
            except Exception:
                result.setdefault("warnings", []).append("sector mapping unavailable")
            if is_etf:
                try:
                    # ETF 最新净值（天天基金-场内基金历史净值明细）。窄日期窗口 → 单页返回
                    # akshare 1.20.41 改名为 fund_exchange_nav_hist_em；py3.10 只能装到 <1.20.40，仍是旧名
                    end = providers._cn_now()
                    start = end - timedelta(days=30)
                    nav_df = _cached_frame(
                        f"etf-basic-nav:{symbol}",
                        lambda: providers._akshare_retry(
                            getattr(ak, "fund_exchange_nav_hist_em", None) or ak.fund_etf_fund_info_em,
                            fund=symbol,
                            start_date=start.strftime("%Y%m%d"),
                            end_date=end.strftime("%Y%m%d"),
                        ),
                    )
                    if nav_df is not None and not nav_df.empty:
                        latest = nav_df.iloc[-1]
                        result["nav"] = latest.get("单位净值")
                        result["accumulated_nav"] = latest.get("累计净值")
                        nav_date = latest.get("净值日期")
                        if nav_date is not None:
                            result["nav_date"] = str(nav_date)[:10]  # datetime.date/Timestamp → ISO date
                    else:
                        result.setdefault("warnings", []).append("ETF NAV unavailable")
                except Exception:
                    result.setdefault("warnings", []).append("ETF NAV unavailable")
            result = providers._clean_row(result)
            if not any(
                value is not None and value != ""
                for key, value in result.items()
                if key not in {"symbol", "market", "is_etf", "warnings", "nav_date"}
            ):
                result["error"] = "Stock information unavailable"
            return result
        else:
            import yfinance as yf

            t = yf.Ticker(providers._yf_hk_symbol(args.symbol))
            info = _yf_info(args.symbol, t)
            return providers._clean_row(
                {
                    "symbol": args.symbol,
                    "market": market,
                    "name": info.get("shortName"),
                    "industry": info.get("industry"),
                    "sector": info.get("sector"),
                    "country": info.get("country"),
                    "exchange": info.get("exchange"),
                    "market_cap": info.get("marketCap"),
                    "employees": info.get("fullTimeEmployees"),
                    "website": info.get("website"),
                    "description": (info.get("longBusinessSummary") or "")[:200],
                }
            )
    except Exception as e:
        return {"error": error_message(e)}


# --------------- chip_distribution ---------------


def cmd_chip_distribution(args):
    if not is_a_share_listing(args.symbol):
        return {"error": "chip_distribution only available for A-shares"}
    try:
        import akshare as ak

        df = providers._akshare_retry(ak.stock_cyq_em, symbol=args.symbol)
        if df is None or df.empty:
            return {"symbol": args.symbol, "error": "Chip distribution data unavailable"}
        latest = df.iloc[-1] if len(df) > 0 else {}
        col_map = {
            "日期": "date",
            "获利比例": "profit_ratio",
            "平均成本": "avg_cost",
            "90%成本": "cost_90pct",
            "90成本-低": "cost_90_low",
            "90成本-高": "cost_90_high",
            "70%成本": "cost_70pct",
            "70成本-低": "cost_70_low",
            "70成本-高": "cost_70_high",
            "集中度": "concentration",
        }
        result = {"symbol": args.symbol}
        for cn_col, en_col in col_map.items():
            val = latest.get(cn_col)
            if val is not None:
                result[en_col] = providers._sanitize(val)
        if "cost_90_high" in result and "cost_90_low" in result:
            high, low = result.get("cost_90_high", 0), result.get("cost_90_low", 0)
            if high and low and (high + low) > 0:
                result["concentration_90"] = round((high - low) / ((high + low) / 2) * 100, 2)
        if "cost_70_high" in result and "cost_70_low" in result:
            h70, l70 = result.get("cost_70_high", 0), result.get("cost_70_low", 0)
            if h70 and l70 and (h70 + l70) > 0:
                result["concentration_70"] = round((h70 - l70) / ((h70 + l70) / 2) * 100, 2)
        return result
    except Exception as e:
        return {"error": error_message(e)}


# --------------- fundamental_context ---------------


def cmd_fundamental_context(args):
    if not is_a_share_listing(args.symbol):
        return {"error": "fundamental_context only available for A-shares"}
    try:
        from concurrent.futures import ThreadPoolExecutor

        raw_sections = getattr(args, "sections", None)
        supported = {"valuation", "profitability", "growth", "dividends"}
        sections = {s.strip() for s in raw_sections.split(",") if s.strip()} if raw_sections else supported
        if not sections or not sections <= supported:
            return {"error": "Expected valuation, profitability, growth or dividends"}
        result = {"symbol": args.symbol}

        def fetch_valuation():
            try:
                quote = quote_a(args.symbol)
                return {
                    "pe": quote.get("pe"),
                    "pe_basis": quote.get("pe_basis"),
                    "pb": quote.get("pb"),
                    "market_cap": quote.get("market_cap"),
                }
            except Exception:
                return {}

        def fetch_financials():
            out = {}
            try:
                df = _financials_a_frame(args.symbol)
                if df is not None and len(df) >= 1:
                    r0 = df.iloc[0]
                    if "profitability" in sections:
                        out["profitability"] = {
                            "roe": providers._sanitize(r0.get("净资产收益率(%)")),
                            "gross_margin": providers._sanitize(r0.get("销售毛利率(%)")),
                            "net_margin": providers._sanitize(r0.get("销售净利率(%)")),
                            "report_date": providers._sanitize(r0.get("日期")),
                        }
                    if "growth" in sections:
                        growth = {}
                        for field, key in [
                            ("主营业务收入增长率(%)", "revenue_yoy"),
                            ("净利润增长率(%)", "net_income_yoy"),
                        ]:
                            v0 = r0.get(field)
                            if v0 is not None:
                                growth[key] = providers._sanitize(v0)
                        out["growth"] = growth
            except Exception:
                pass
            return out

        def fetch_dividends():
            try:
                import akshare as ak

                div_df = providers._akshare_retry(
                    ak.stock_history_dividend_detail, symbol=_canonical_symbol(args.symbol), indicator="分红", retries=0
                )
                if div_df is not None and not div_df.empty:
                    return [_dividend_a_row(row) for row in div_df.head(5).to_dict("records")]
            except Exception:
                pass
            return None

        tasks = {}
        if "valuation" in sections:
            tasks["valuation"] = fetch_valuation
        if "profitability" in sections or "growth" in sections:
            tasks["financials"] = fetch_financials
        if "dividends" in sections:
            tasks["dividends"] = fetch_dividends

        with socket_timeout(15):
            if len(tasks) > 1:
                with ThreadPoolExecutor(max_workers=len(tasks)) as pool:
                    futures = {name: pool.submit(fn) for name, fn in tasks.items()}
                    collected = {name: future.result() for name, future in futures.items()}
            else:
                collected = {name: fn() for name, fn in tasks.items()}

        if "valuation" in collected:
            result["valuation"] = collected["valuation"]
        if "financials" in collected:
            result.update(collected["financials"])
        if collected.get("dividends") is not None:
            result["dividends"] = collected["dividends"]

        def has_data(section):
            if section == "dividends":
                return any(row.get("plan") or row.get("record_date") for row in result.get("dividends", []))
            return any(
                finite_float(value) is not None
                for key, value in result.get(section, {}).items()
                if key not in {"pe_basis", "report_date"}
            )

        missing = sorted(section for section in sections if not has_data(section))
        if len(missing) == len(sections):
            result["error"] = "No requested fundamental data available"
        elif missing:
            result["warnings"] = [f"Unavailable fundamental data: {', '.join(missing)}"]
        return result
    except Exception as e:
        return {"error": error_message(e)}


# --------------- short-term sentiment / margin / northbound (extracted to _stock_short_term.py) ---------------

from _stock_short_term import (  # noqa: E402, F401
    _MARGIN_COLUMNS,
    _dragon_tiger_em,
    _dragon_tiger_sina,
    _hot_stocks_baidu,
    _hot_stocks_em,
    _northbound_row_is_shell,
    _resolve_cn_data_date,
    _strip_exchange_prefix,
    cmd_dragon_tiger,
    cmd_hot_stocks,
    cmd_limit_up_pool,
    cmd_margin_trading,
    cmd_northbound_flow,
)

# --------------- CLI ---------------


def output(data):
    print(json.dumps(json_safe(data), ensure_ascii=False, allow_nan=False, default=str))


def _build_parser(*, exit_on_error: bool = True) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Stock data fetcher", exit_on_error=exit_on_error)
    sub = parser.add_subparsers(dest="command")

    def add_sub(name: str):
        return sub.add_parser(name, exit_on_error=exit_on_error)

    p_kline = add_sub("kline")
    p_kline.add_argument("symbol")
    p_kline.add_argument("--period", default="daily", choices=["daily", "weekly", "monthly"])
    p_kline.add_argument("--count", type=_kline_count, default=60)

    p_quote = add_sub("quote")
    p_quote.add_argument("symbol")

    p_quotes = add_sub("quotes")
    p_quotes.add_argument("symbols", help=f"comma-separated, at most {QUOTES_MAX}")
    p_quotes.add_argument(
        "--watchlist", action="store_true", help="use watchlist quotes with fund NAV and TIAA metadata"
    )

    p_klines = add_sub("klines")
    p_klines.add_argument("symbols", help=f"comma-separated, at most {QUOTES_MAX}; daily bars")
    p_klines.add_argument("--count", type=_kline_count, default=30)

    p_fund_quote = add_sub("fund_quote")
    p_fund_quote.add_argument("symbol")

    p_cf = add_sub("capital_flow")
    p_cf.add_argument("symbol", nargs="?", default="")
    p_cf.add_argument("--mode", default="detail", choices=["detail", "summary", "sector_flow"])

    p_news = add_sub("news")
    p_news.add_argument("symbol")
    p_news.add_argument("--days", type=int, default=3)

    p_fin = add_sub("financials")
    p_fin.add_argument("symbol")
    p_fin.add_argument("--periods", type=int, default=1)
    p_fin.add_argument("--annual", action="store_true", help="Select annual reports; periods=10 requests ten years")
    p_fin.add_argument("--as-of", help="Point-in-time financials cutoff YYYY-MM-DD (no look-ahead)")
    p_fin.add_argument("--consensus-as-of", help="Historical analyst estimates through YYYY-MM-DD")
    p_fin.add_argument("--include-consensus", action="store_true", help="Add analyst estimates")
    p_fin.add_argument("--include-dcf-inputs", action="store_true", help="Add annual A/HK/US DCF input fields")

    p_snap = add_sub("market_snapshot")
    p_snap.add_argument("--market", default="A", choices=["A", "HK", "US"])
    p_snap.add_argument("--filters", default="{}", help="JSON screener filters; market_cap_min bounds the scan")

    p_idx = add_sub("market_indices")
    p_idx.add_argument("--region", default="cn", choices=["cn", "hk", "us", "jp", "kr", "tw"])

    p_sec = add_sub("sector_rankings")
    p_sec.add_argument("--top", type=int, default=10)
    p_sec.add_argument("--direction", default="top", choices=["top", "bottom", "both"])
    p_sec.add_argument("--board-type", default="industry", choices=["industry", "concept"])
    p_sec.add_argument("--market", default="A", choices=["A", "HK", "US"])

    p_cons = add_sub("sector_constituents")
    p_cons.add_argument("sector")
    p_cons.add_argument("--board-type", default="auto", choices=["industry", "concept", "auto"])

    p_rss = add_sub("resolve_stock_sectors")
    p_rss.add_argument("symbol")

    p_info = add_sub("stock_info")
    p_info.add_argument("symbol")

    p_chip = add_sub("chip_distribution")
    p_chip.add_argument("symbol")

    p_stats = add_sub("market_stats")
    p_stats.add_argument("--market", default="A", choices=["A", "HK", "US"])

    p_fund = add_sub("fundamental_context")
    p_fund.add_argument("symbol")
    p_fund.add_argument(
        "--sections", default=None, help="Optional comma-separated sections: valuation,profitability,growth,dividends"
    )

    p_zt = add_sub("limit_up_pool")
    p_zt.add_argument("--date", default=None, help="Trading date in YYYYMMDD format (default: today)")

    p_lhb = add_sub("dragon_tiger")
    p_lhb.add_argument("--date", default=None, help="Trading date in YYYY-MM-DD format (default: today)")
    p_lhb.add_argument("--symbol", default=None, help="Filter to a single stock code")
    p_lhb.add_argument("--top", type=int, default=20)

    p_hot = add_sub("hot_stocks")
    p_hot.add_argument("--top", type=int, default=20)

    p_margin = add_sub("margin_trading")
    p_margin.add_argument("symbol")
    p_margin.add_argument("--days", type=int, default=10)
    p_margin.add_argument("--include-ratio", action="store_true", help="Add same-day margin buys / CNY turnover")

    p_nb = add_sub("northbound_flow")
    p_nb.add_argument("--days", type=int, default=10)

    p_if = add_sub("income_flow")
    p_if.add_argument("symbol")
    p_if.add_argument("--freq", choices=["quarterly", "annual"], default="quarterly")
    p_if.add_argument("--periods", type=int, default=6)
    return parser


def cmd_income_flow(args):
    from _income_flow import get_income_flow

    try:
        return get_income_flow(args.symbol, freq=args.freq, periods=args.periods)
    except Exception as exc:
        return {"error": error_message(exc)}


def execute(args: argparse.Namespace):
    # CLI and in-process callers must route the exact symbol passed to each data source.
    if getattr(args, "symbol", None):
        args.symbol = args.symbol.strip()
    dispatch = {
        "kline": cmd_kline,
        "quote": cmd_quote,
        "quotes": cmd_quotes,
        "klines": cmd_klines,
        "fund_quote": cmd_fund_quote,
        "capital_flow": cmd_capital_flow,
        "news": cmd_news,
        "financials": cmd_financials,
        "market_snapshot": cmd_market_snapshot,
        "market_indices": cmd_market_indices,
        "sector_rankings": cmd_sector_rankings,
        "sector_constituents": cmd_sector_constituents,
        "resolve_stock_sectors": lambda a: resolve_stock_sectors(a.symbol),
        "stock_info": cmd_stock_info,
        "chip_distribution": cmd_chip_distribution,
        "market_stats": cmd_market_stats,
        "fundamental_context": cmd_fundamental_context,
        "limit_up_pool": cmd_limit_up_pool,
        "dragon_tiger": cmd_dragon_tiger,
        "hot_stocks": cmd_hot_stocks,
        "margin_trading": cmd_margin_trading,
        "northbound_flow": cmd_northbound_flow,
        "income_flow": cmd_income_flow,
    }
    return dispatch[args.command](args)


def main():
    global _BATCH_TIMED_OUT
    _BATCH_TIMED_OUT = False
    parser = _build_parser()
    args = parser.parse_args()
    if not args.command:
        parser.print_help()
        sys.exit(1)

    # Provider libraries (baostock etc.) print prose to stdout on failure,
    # which would corrupt the JSON-only contract — divert that noise to stderr.
    with contextlib.redirect_stdout(sys.stderr):
        result = execute(args)
    output(result)
    if isinstance(result, dict) and "error" in result:
        sys.exit(1)
    if args.command in ("quotes", "klines") and _BATCH_TIMED_OUT:
        worker = sys.modules.get("_worker") or sys.modules.get("tools._worker")
        if worker is not None and getattr(worker, "is_active", lambda: False)():
            worker.request_retire()
        else:
            # Timed-out daemon threads may hold stderr; normal shutdown would then abort and drop valid rows.
            sys.stdout.flush()
            os._exit(0)


if __name__ == "__main__":
    utf8_stdio()
    main()
