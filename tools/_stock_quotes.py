"""Single-symbol quotes, listing factors and market-session freshness."""

import contextlib
import os
import re
from argparse import Namespace
from datetime import date, datetime
from zoneinfo import ZoneInfo

import _stock_providers as providers
from _fund_data import _quote_tiaa, cmd_fund_quote
from _stock_codes import (
    _A_PREFIXED_RE,
    _TENCENT_HK_INDEX,
    _cn_code,
    detect_market,
    normalize_stock_code,
)
from _stock_indices import _quote_tencent_hk_index
from _subproc import error_message, http_get, socket_timeout


def _hk_tencent_fields(symbols: list[str], *, batch_errors: list[str] | None = None) -> dict[str, list[str]]:
    from concurrent.futures import ThreadPoolExecutor

    by_code = {providers._tencent_hk_code(symbol): symbol for symbol in symbols}
    codes = list(by_code)
    batches = [codes[i : i + 60] for i in range(0, len(codes), 60)]
    result = {}
    with ThreadPoolExecutor(max_workers=4) as pool:
        for batch, future in [(batch, pool.submit(providers._tencent_batch_fields, batch)) for batch in batches]:
            try:
                quotes = future.result()
            except OSError as exc:
                if batch_errors is None:
                    raise
                batch_errors.append(f"{len(batch)} quotes ({type(exc).__name__})")
                continue
            result.update(
                {
                    by_code[code]: fields
                    for code, fields in quotes.items()
                    if code in by_code and (providers._parse_float(fields[3]) or 0) > 0
                }
            )
    return result


def _tencent_hk_factors(fields: list[str]) -> dict[str, float | None]:
    fields += [""] * (59 - len(fields))
    return {
        "pe": providers._sanitize(providers._parse_float(fields[57]) or None),
        "pb": providers._sanitize(providers._parse_float(fields[58]) or None),
        "dividend_yield": providers._sanitize(providers._parse_float(fields[47])),
    }


def hk_quote_factors(symbols: list[str]) -> tuple[dict[str, dict[str, float | None]], list[str]]:
    batch_errors: list[str] = []
    quotes = _hk_tencent_fields(symbols, batch_errors=batch_errors)
    return {symbol: _tencent_hk_factors(fields) for symbol, fields in quotes.items()}, batch_errors


def _quote_tencent(symbol: str) -> dict:
    """Tencent A/HK/US quote via qt.gtimg.cn, with a GBK-encoded `~` payload.

    A-share turnover is 万元; HK/US turnover is already HKD/USD. Market cap is 亿
    in the quote currency; normalize monetary fields to currency units."""
    market = detect_market(symbol)
    if market == "HK":
        # Tencent's hk feed is delayed 15 minutes; r_hk uses the same fields for live quotes.
        code = f"r_{providers._tencent_hk_code(symbol)}"
    elif market == "US":
        code = providers._tencent_us_code(symbol)
    else:
        code = _cn_code(symbol)
    f = providers._tencent_fields(code)
    if len(f) < 35 or not f[1]:
        raise ValueError(f"tencent returned no quote for {symbol}")
    row = providers._clean_row(providers._tencent_payload_row(f, symbol))
    if market != "A" and (row["price"] is None or row["price"] <= 0):
        raise ValueError(f"tencent returned no quote for {symbol}")
    if normalize_stock_code(symbol)["is_etf"]:
        # f[73] is total fund shares and f[78] the intraday IOPV (blank for money/bond ETFs);
        # premium matches _quote_eastmoney.
        iopv = providers._parse_float(f[78]) if len(f) > 78 else None
        price = row.get("price")
        row.update(
            is_etf=True,
            fund_shares=providers._parse_float(f[73]) if len(f) > 73 else None,
            iopv=iopv,
            premium_discount_rate=round((price - iopv) / iopv * 100, 4) if price is not None and iopv else None,
        )
    return row


def _quote_sina(symbol: str) -> dict:
    """Sina quote via hq.sinajs.cn. Requires a finance.sina.com.cn Referer or the
    endpoint answers 403. GBK-encoded CSV; volume arrives in 股 → normalized to 手."""

    code = _cn_code(symbol)
    resp = http_get(
        f"https://hq.sinajs.cn/list={code}",
        headers={"Referer": "https://finance.sina.com.cn"},
        timeout=10,
    )
    resp.raise_for_status()
    if resp.content.strip() == f'var hq_str_{code}="";'.encode():
        raise providers._QuoteMissing(f"sina returned no quote for {symbol}")
    f = providers._gbk_var_payload(resp.content).split(",")
    if len(f) < 10 or not f[0]:
        raise ValueError(f"sina returned no quote for {symbol}")
    price = providers._parse_float(f[3])
    prev_close = providers._parse_float(f[2])
    volume = providers._parse_float(f[8])
    row = {
        "symbol": symbol,
        "name": f[0],
        "price": price,
        "change": (price - prev_close) if price is not None and prev_close else None,
        "change_pct": ((price / prev_close) - 1) * 100 if price is not None and prev_close else None,
        "volume": volume / 100 if volume is not None else None,
        "turnover": providers._parse_float(f[9]),  # already 元
        "high": providers._parse_float(f[4]),
        "low": providers._parse_float(f[5]),
        "open": providers._parse_float(f[1]),
        "prev_close": prev_close,
        "data_as_of": providers._quote_time(f"{f[30]} {f[31]}", "%Y-%m-%d %H:%M:%S") if len(f) > 31 else None,
    }
    if normalize_stock_code(symbol)["is_etf"]:
        row["is_etf"] = True
    return providers._clean_row(row)


def _quote_tushare(symbol: str) -> dict:
    """Tushare realtime quote via HTTP API."""
    ts_code = f"{symbol}.SH" if symbol.startswith(("6", "9", "5")) else f"{symbol}.SZ"

    columns, items = providers._tushare("realtime_quote", {"ts_code": ts_code}, error="tushare quote failed")
    row = dict(zip(columns, items[0]))
    return providers._clean_row(
        {
            "symbol": symbol,
            "name": row.get("name"),
            "price": row.get("price"),
            "change": row.get("change"),
            "change_pct": row.get("pct_chg"),
            "volume": row.get("vol"),
            "turnover": row.get("amount"),
            "high": row.get("high"),
            "low": row.get("low"),
            "open": row.get("open"),
            "prev_close": row.get("pre_close"),
        }
    )


def _quote_longbridge(symbol: str) -> dict:
    """Longbridge realtime quote."""

    app_key = os.environ.get("LONGBRIDGE_APP_KEY")
    app_secret = os.environ.get("LONGBRIDGE_APP_SECRET")
    access_token = os.environ.get("LONGBRIDGE_ACCESS_TOKEN")
    if not all([app_key, app_secret, access_token]):
        raise ValueError("LONGBRIDGE credentials not set")

    from longport.openapi import Config, QuoteContext

    config = Config(app_key=app_key, app_secret=app_secret, access_token=access_token)
    ctx = QuoteContext(config)

    quotes = ctx.quote([symbol])
    if not quotes:
        raise ValueError(f"longbridge returned no quote for {symbol}")

    q = quotes[0]
    timestamp = getattr(q, "timestamp", None)
    prev_close = float(q.prev_close) if q.prev_close else None
    price = providers._parse_float(q.last_done)
    return providers._clean_row(
        {
            "symbol": symbol,
            "data_as_of": timestamp.isoformat()
            if isinstance(timestamp, datetime) and timestamp.utcoffset() is not None
            else None,
            "name": getattr(q, "symbol", symbol),
            "price": price,
            "change": (price - prev_close) if price and prev_close else None,
            "change_pct": float(q.change_rate) * 100 if getattr(q, "change_rate", None) else None,
            "volume": int(q.volume) if q.volume else None,
            "turnover": float(q.turnover) if getattr(q, "turnover", None) else None,
            "high": float(q.high) if q.high else None,
            "low": float(q.low) if q.low else None,
            "open": float(q.open) if q.open else None,
            "prev_close": prev_close,
        }
    )


def _quote_alphavantage(symbol: str) -> dict:
    """Alpha Vantage quote. US stocks only."""

    api_key = os.environ.get("ALPHAVANTAGE_API_KEY")
    if not api_key:
        raise ValueError("ALPHAVANTAGE_API_KEY not set")

    resp = http_get(
        "https://www.alphavantage.co/query",
        params={"function": "GLOBAL_QUOTE", "symbol": symbol, "apikey": api_key},
        timeout=20,
    )
    data = resp.json()
    gq = data.get("Global Quote")
    if not gq:
        raise ValueError(f"alphavantage quote failed for {symbol}")

    trading_day = None
    with contextlib.suppress(ValueError, TypeError):
        trading_day = date.fromisoformat(gq.get("07. latest trading day")).isoformat()
    return providers._clean_row(
        {
            "symbol": symbol,
            "data_as_of": trading_day,
            "price": providers._parse_float(gq.get("05. price")),
            "change": float(gq.get("09. change", 0)),
            "change_pct": float(gq.get("10. change percent", "0").rstrip("%")),
            "volume": int(gq.get("06. volume", 0)),
            "high": float(gq.get("03. high", 0)),
            "low": float(gq.get("04. low", 0)),
            "open": float(gq.get("02. open", 0)),
            "prev_close": float(gq.get("08. previous close", 0)),
        }
    )


def _em_secid(symbol: str) -> str:
    code = _cn_code(symbol)
    return f"{1 if code[:2] == 'sh' else 0}.{code[2:]}"


_EM_QUOTE_FIELDS = "f2,f3,f4,f5,f6,f7,f8,f9,f10,f12,f14,f15,f16,f17,f18,f20,f23,f24,f38,f441"


def _quote_eastmoney(symbol: str) -> dict:
    """One-code eastmoney quote. ETFs add iopv (盘中实时估值), fund_shares (最新份额) and
    premium_discount_rate = (price - iopv) / iopv * 100 (positive = 溢价); None without an IOPV."""
    row = next(
        (r for r in providers._em_ulist([_em_secid(symbol)], _EM_QUOTE_FIELDS) if str(r.get("f12")) == symbol), {}
    )

    def value(key):
        return providers._parse_float(row.get(key))

    if value("f2") is None:
        raise ValueError(f"eastmoney returned no quote for {symbol}")
    result = {
        "symbol": symbol,
        "name": row.get("f14"),
        "price": value("f2"),
        "change": value("f4"),
        "change_pct": value("f3"),
        "volume": value("f5"),
        "turnover": value("f6"),
        "high": value("f15"),
        "low": value("f16"),
        "open": value("f17"),
        "prev_close": value("f18"),
        "market_cap": value("f20"),
        "turnover_rate": value("f8"),
        "volume_ratio": value("f10"),
    }
    if normalize_stock_code(symbol)["is_etf"]:
        price, iopv = result["price"], value("f441")
        premium = round((price - iopv) / iopv * 100, 4) if iopv else None
        result.update(is_etf=True, iopv=iopv, fund_shares=value("f38"), premium_discount_rate=premium)
    else:
        result.update(
            pe=value("f9"), pe_basis="dynamic", pb=value("f23"), amplitude=value("f7"), change_pct_60d=value("f24")
        )
    return providers._clean_row(result)


def quote_a(symbol: str, evidence: bool = False) -> dict:
    """A-share quote with failover: tencent → eastmoney → tushare → sina, one code per request.

    Explicitly-prefixed symbols (sh000001, typically indices) go straight to
    tencent/sina — a bare secid would be ambiguous (sh000001 vs sz000001). ETF quotes use their own
    chain key (quote_a_etf) so a stock-side winner never reorders the ETF chain."""
    if _A_PREFIXED_RE.fullmatch(symbol):
        sources = [("tencent", lambda: _quote_tencent(symbol)), ("sina", lambda: _quote_sina(symbol))]
        with socket_timeout(25):
            return providers._failover(sources, label=f"quote_a:{symbol}", evidence=evidence, require_price=True)
    is_etf = normalize_stock_code(symbol)["is_etf"]
    sources = [
        ("tencent", lambda: _quote_tencent(symbol)),
        ("eastmoney", lambda: _quote_eastmoney(symbol)),
        ("tushare", lambda: _quote_tushare(symbol)),
        ("sina", lambda: _quote_sina(symbol)),
    ]
    chain = "quote_a_etf" if is_etf else "quote_a"
    with socket_timeout(25):
        return providers._failover(sources, label=f"{chain}:{symbol}", evidence=evidence, require_price=True)


def _quote_yfinance(symbol: str) -> dict:
    import yfinance as yf

    t = yf.Ticker(providers._yf_hk_symbol(symbol))
    info = t.info
    if not info:
        raise ValueError(f"No data for {symbol}")
    return providers._clean_row(
        {
            "symbol": symbol,
            "data_as_of": providers._unix_quote_time(info.get("regularMarketTime")),
            "name": info.get("shortName"),
            "price": providers._yahoo_price(info),
            "change": info.get("regularMarketChange"),
            "change_pct": info.get("regularMarketChangePercent"),
            "volume": info.get("regularMarketVolume"),
            "high": info.get("regularMarketDayHigh"),
            "low": info.get("regularMarketDayLow"),
            "open": info.get("regularMarketOpen"),
            "prev_close": info.get("regularMarketPreviousClose"),
            "market_cap": info.get("marketCap"),
            "pe": info.get("trailingPE"),
            "pe_basis": "trailing",
            "pb": info.get("priceToBook"),
        }
    )


def _quote_finnhub(symbol: str) -> dict:

    api_key = os.environ.get("FINNHUB_API_KEY")
    if not api_key:
        raise ValueError("FINNHUB_API_KEY not set")
    import finnhub

    client = finnhub.Client(api_key=api_key)
    q = client.quote(providers._hk_ticker(symbol))
    if not q or q.get("c") is None or q["c"] == 0:
        raise ValueError(f"finnhub returned no quote for {symbol}")
    return providers._clean_row(
        {
            "symbol": symbol,
            "data_as_of": providers._unix_quote_time(q.get("t")),
            "price": q["c"],
            "change": q["d"],
            "change_pct": q["dp"],
            "high": q["h"],
            "low": q["l"],
            "open": q["o"],
            "prev_close": q["pc"],
        }
    )


def quote_yf(symbol: str, evidence: bool = False) -> dict:
    """HK/US/JP/KR/TW quote; see providers._yf_failover for the chain."""
    if symbol.upper() in _TENCENT_HK_INDEX:
        sources = [("tencent", lambda: {"symbol": symbol, **_quote_tencent_hk_index(symbol.upper())})]
        return providers._failover(sources, label=f"quote_hk_index:{symbol}", evidence=evidence, require_price=True)
    return providers._yf_failover(
        symbol,
        lambda: _quote_yfinance(symbol),
        lambda: _quote_tencent(symbol),
        lambda: _quote_finnhub(symbol),
        lambda: _quote_longbridge(symbol),
        lambda: _quote_alphavantage(symbol),
        label=f"quote:{symbol}",
        evidence=evidence,
        require_price=True,
    )


def _quote_stale_marker(market: str):
    """Stale-data annotation for a quote fetched outside the market's live session.

    Quotes carry no date of their own, so a weekend/holiday or pre-market call
    would otherwise present the last trading day's close as if it were live
    (issue #31 follow-up). Returns None — no annotation — during live sessions
    and post-market (today's close), or when the calendar is unavailable.
    pre_market covers the call-auction window (e.g. CN 09:15-09:29), where the
    quote is actually auction-indicative — an accepted approximation rather than
    hand-maintaining per-market auction start times."""
    from trading_calendar import market_phase, prev_trading_days

    # detect_market labels A-shares "A"; the trading calendar calls the same market "CN"
    cal_market = "CN" if market == "A" else market
    try:
        info = market_phase(cal_market)
        if info.get("error") or info.get("phase") not in ("closed", "pre_market"):
            return None
        prev = prev_trading_days(cal_market, 1, from_date=info["date"])
    except Exception:
        return None  # calendar unavailable — don't guess
    if not prev:
        return None
    as_of = prev[0]
    return {
        "as_of": as_of,
        "as_of_basis": "trading_calendar",
        "stale": True,
        "note": f"market is not in a live session; quote is the last completed trading day {as_of}'s close",
    }


def cmd_quote(args):
    requested = args.symbol.strip()
    watchlist = getattr(args, "watchlist", False)
    if re.fullmatch(r"TIAA\d{6}", requested, re.IGNORECASE):
        return _quote_tiaa(requested.upper(), include_disclosures=not watchlist)
    market = detect_market(requested)
    # Preserve explicit exchange prefixes for stocks and indices sharing a fund code.
    fund_fallback = watchlist and re.fullmatch(r"[0-9]{6}", requested)
    symbol = _cn_code(requested) if fund_fallback else requested
    try:
        result = quote_a(symbol, evidence=True) if market == "A" else quote_yf(symbol, evidence=True)
    except Exception as e:
        result = {"error": error_message(e)}
        if fund_fallback and isinstance(e, providers._ExchangeQuoteMissing):
            fund = cmd_fund_quote(Namespace(symbol=requested), trend_count=30)
            if "error" in fund:
                return {"error": f"fund_quote:{requested}: {fund['error']}"}
            return fund
    # Exchange quotes cannot see open-end funds. Stock-only prefixes (SH 60/68, ChiNext 30, BSE) keep the bare error.
    if (
        isinstance(result, dict)
        and "error" in result
        and re.fullmatch(r"\d{6}", requested)
        and not re.match(r"(?:60|68|30|43|83|87|92)", requested)
    ):
        result["hint"] = f"{requested} 若为场外公募基金，请改用 get_fund_quote（stock_data.py fund_quote {requested}）"
        return result
    if isinstance(result, dict) and "error" not in result:
        if fund_fallback and "symbol" in result:
            result["symbol"] = requested
        marker = _quote_stale_marker(market)
        if marker:
            result.update(marker)
        result.setdefault("data_as_of", None)
        if result["data_as_of"]:
            result["as_of"] = result["data_as_of"]
            result["as_of_basis"] = "provider"
            if marker:
                result["calendar_as_of"] = marker["as_of"]
                result["note"] = (
                    "Quote time is supplied by the provider; the market calendar is a separate freshness hint"
                )
            try:
                from trading_calendar import market_phase

                info = market_phase("CN" if market == "A" else market)
                value = result["data_as_of"]
                quoted_day = date.fromisoformat(value) if len(value) == 10 else None
                quoted = datetime.fromisoformat(value)
                if quoted.tzinfo:
                    quoted_day = quoted.astimezone(ZoneInfo(info["timezone"])).date()
                if quoted_day and quoted_day.isoformat() < info["date"]:
                    result["stale"] = True
                    result["note"] = "Provider quote predates the current market date"
            except (ValueError, KeyError, TypeError, OSError):
                pass  # Calendar/timestamp unavailable: retain the provider evidence without guessing.
    return result
