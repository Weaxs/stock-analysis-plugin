"""Market index prices and regional index lists."""

import contextlib
from datetime import datetime, timezone

import _stock_providers as providers
from _stock_codes import (
    _REGION_INDEX_SYMBOLS,
    _TENCENT_HK_INDEX,
)
from _subproc import error_message, socket_timeout


def _quote_tencent_hk_index(symbol: str) -> dict:
    """Tencent r_hk index quote, using the same `~` field positions as _tencent_payload_row.
    Volume is omitted: the index feed's volume field has no confirmed unit."""
    f = providers._tencent_fields(f"r_{_TENCENT_HK_INDEX[symbol]}")
    price = providers._parse_float(f[3]) if len(f) > 34 else None
    if not providers._valid_quote_price(price):
        raise ValueError(f"tencent returned no quote for {symbol}")
    return {
        "price": price,
        "change": providers._parse_float(f[31]),
        "change_pct": providers._parse_float(f[32]),
        "high": providers._parse_float(f[33]),
        "low": providers._parse_float(f[34]),
        "open": providers._parse_float(f[5]),
        "prev_close": providers._parse_float(f[4]),
        "source": "tencent",
        "data_as_of": providers._quote_time(f[30], "%Y/%m/%d %H:%M:%S"),
        "fetched_at": datetime.now(timezone.utc).isoformat(),
    }


_CN_INDICES = [
    ("sh000001", "上证指数"),
    ("sz399001", "深证成指"),
    ("sz399006", "创业板指"),
    ("sh000688", "科创50"),
    ("sh000300", "沪深300"),
    ("sh000016", "上证50"),
]


_EM_INDEX_FIELDS = (
    ("price", "f2"),
    ("change", "f4"),
    ("change_pct", "f3"),
    ("volume", "f5"),
    ("turnover", "f6"),
    ("high", "f15"),
    ("low", "f16"),
    ("open", "f17"),
    ("prev_close", "f18"),
)


def _cn_indices_eastmoney() -> dict:
    secids = {f"{1 if code[:2] == 'sh' else 0}.{code[2:]}": code for code, _ in _CN_INDICES}
    quotes = {}
    for row in providers._em_ulist(list(secids), "f2,f3,f4,f5,f6,f12,f13,f14,f15,f16,f17,f18,f124"):
        code = secids.get(f"{row.get('f13')}.{row.get('f12')}")
        if code and providers._valid_quote_price(providers._parse_float(row.get("f2"))):
            quotes[code] = {
                "name": row.get("f14"),
                "data_as_of": providers._unix_quote_time(providers._parse_float(row.get("f124"))),
            } | {key: providers._parse_float(row.get(col)) for key, col in _EM_INDEX_FIELDS}
    return quotes


def cmd_market_indices(args):
    region = args.region.lower()
    try:
        if region == "cn":
            with socket_timeout(25):
                quotes = {}
                with contextlib.suppress(Exception):
                    quotes = _cn_indices_eastmoney()
                missing = [code for code, _ in _CN_INDICES if code not in quotes]
                if missing:
                    with contextlib.suppress(Exception):
                        quotes.update(providers._cn_indices_tencent(missing))
                if not quotes:
                    return {"error": "market_indices_cn: no valid quotes from eastmoney or tencent"}
            return [
                providers._clean_row({"code": code, **quotes[code]})
                if code in quotes
                else {"code": code, "name": name, "note": "data unavailable"}
                for code, name in _CN_INDICES
            ]
        elif region in _REGION_INDEX_SYMBOLS:
            from concurrent.futures import ThreadPoolExecutor

            import yfinance as yf

            symbols = _REGION_INDEX_SYMBOLS[region]

            def fetch_index(item):
                sym, name = item
                try:
                    if sym in _TENCENT_HK_INDEX:
                        return providers._clean_row({"code": sym, "name": name, **_quote_tencent_hk_index(sym)})
                    info = yf.Ticker(sym).info
                    return providers._clean_row(
                        {
                            "code": sym,
                            "name": name,
                            "price": providers._yahoo_price(info),
                            "change": info.get("regularMarketChange"),
                            "change_pct": info.get("regularMarketChangePercent"),
                            "volume": info.get("regularMarketVolume"),
                            "high": info.get("regularMarketDayHigh"),
                            "low": info.get("regularMarketDayLow"),
                            "open": info.get("regularMarketOpen"),
                            "prev_close": info.get("regularMarketPreviousClose"),
                            "source": "yfinance",
                            "data_as_of": providers._unix_quote_time(info.get("regularMarketTime")),
                            "fetched_at": datetime.now(timezone.utc).isoformat(),
                        }
                    )
                except Exception:
                    return {"code": sym, "name": name, "note": "data unavailable"}

            # Preserve provider order while overlapping independent quote requests.
            with ThreadPoolExecutor(max_workers=min(4, len(symbols))) as pool:
                return list(pool.map(fetch_index, symbols.items()))
        return {"error": f"Unknown region: {region}"}
    except Exception as e:
        return {"error": error_message(e)}
