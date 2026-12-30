"""Adjusted price histories, region-specific source selection and cache slicing."""

import json
import math
import os
import re
from datetime import datetime, timedelta, timezone

import _stock_providers as providers
from _cache import cached
from _stock_codes import (
    _A_INDEX_RE,
    _A_PREFIXED_RE,
    _INDEX_MARKETS,
    _TENCENT_HK_INDEX,
    _cn_code,
    detect_market,
    normalize_stock_code,
)
from _subproc import error_message, http_get, socket_timeout


def _kline_tencent(symbol: str, period: str, count: int) -> list:
    """Tencent kline via web.ifzq.gtimg.cn. Rows are [date, open, close, high, low,
    volume] ascending (A: 手, HK/US: shares); raw series are accepted only for explicit indices.
    HK/US stocks need the hk/us endpoints: the generic one ignores qfq for them."""

    p_map = {"daily": "day", "weekly": "week", "monthly": "month"}
    p = p_map.get(period, "day")
    market = detect_market(symbol)
    hk_index = symbol.upper() in _TENCENT_HK_INDEX
    endpoint = "fqkline"
    if hk_index:
        code = _TENCENT_HK_INDEX[symbol.upper()]
    elif market == "HK":
        endpoint, code = "hkfqkline", providers._tencent_hk_code(symbol)
    elif market == "US":
        # usfqkline only adjusts the exchange-suffixed code (AAPL.OQ) that the quote API reports.
        f = providers._tencent_fields(providers._tencent_us_code(symbol))
        if len(f) < 3 or not f[2]:
            raise ValueError(f"tencent returned no quote for {symbol}")
        endpoint, code = "usfqkline", f"us{f[2]}"
    else:
        code = _cn_code(symbol)
    resp = http_get(
        f"https://web.ifzq.gtimg.cn/appstock/app/{endpoint}/get",
        params={"param": f"{code},{p},,,{count},qfq"},
        timeout=10,
    )
    data = resp.json()
    if data.get("code") != 0:
        raise ValueError("tencent kline failed")
    node = data.get("data", {}).get(code, {})
    raw = _A_INDEX_RE.fullmatch(symbol) or hk_index
    rows = node.get(p) if raw else node.get(f"qfq{p}")
    if not rows:
        raise ValueError("tencent kline returned empty data for required adjustment")
    extra = {} if market == "A" else {"adjusted": "none" if raw else "qfq"}
    return [
        providers._clean_row(
            {
                "date": r[0],
                "open": providers._parse_float(r[1]),
                "high": providers._parse_float(r[3]),
                "low": providers._parse_float(r[4]),
                "close": providers._parse_float(r[2]),
                "volume": providers._parse_float(r[5]),
                **extra,
            }
        )
        for r in rows[-count:]
    ]


def _kline_sina(symbol: str, period: str, count: int) -> list:
    """Sina daily kline via quotes.sina.cn (JSONP-wrapped; scale=240 = daily is the
    only supported period). Unadjusted; volume arrives in 股 → normalized to 手."""
    if period != "daily":
        raise ValueError("sina kline supports daily period only")
    resp = http_get(
        "https://quotes.sina.cn/cn/api/jsonp_v2.php/var%20_k=/CN_MarketDataService.getKLineData",
        params={"symbol": _cn_code(symbol), "scale": "240", "ma": "no", "datalen": str(min(count, 1023))},
        headers={"Referer": "https://finance.sina.com.cn"},
        timeout=10,
    )
    text = resp.text
    start, end = text.find("["), text.rfind("]")
    if start < 0 or end <= start:
        raise ValueError("sina kline returned unparseable data")
    rows = json.loads(text[start : end + 1])
    if not rows:
        raise ValueError("sina kline returned empty data")
    result = []
    for r in rows[-count:]:
        volume = providers._parse_float(r.get("volume"))
        result.append(
            providers._clean_row(
                {
                    "date": r.get("day"),
                    "open": providers._parse_float(r.get("open")),
                    "high": providers._parse_float(r.get("high")),
                    "low": providers._parse_float(r.get("low")),
                    "close": providers._parse_float(r.get("close")),
                    "volume": volume / 100 if volume is not None else None,
                }
            )
        )
    return result


def kline_a(symbol: str, period: str, count: int, evidence: bool = False) -> list:
    """A-share qfq kline: akshare → tushare → efinance → tencent → baostock.

    Explicit indices keep raw points; unadjusted stock sources never enter the chain."""
    if _A_INDEX_RE.fullmatch(symbol):
        sources = [
            ("tencent", lambda: _kline_tencent(symbol, period, count)),
            ("sina", lambda: _kline_sina(symbol, period, count)),
            ("baostock", lambda: providers._kline_baostock(symbol, period, count)),
        ]
    else:
        symbol = symbol[2:] if _A_PREFIXED_RE.fullmatch(symbol) else symbol
        sources = [
            ("akshare", lambda: providers._kline_akshare(symbol, period, count)),
            ("tushare", lambda: _kline_tushare(symbol, period, count)),
            ("efinance", lambda: providers._kline_efinance(symbol, period, count)),
            ("tencent", lambda: _kline_tencent(symbol, period, count)),
            ("baostock", lambda: providers._kline_baostock(symbol, period, count)),
        ]
    with socket_timeout(25):
        return providers._failover(sources, label=f"kline_a:{symbol}", evidence=evidence)


def _kline_tushare(symbol: str, period: str, count: int) -> list:
    """Tushare qfq kline via daily factors or the adjusted week/month endpoint."""

    import pandas as pd

    if not os.environ.get("TUSHARE_TOKEN"):
        raise ValueError("TUSHARE_TOKEN not set")
    if normalize_stock_code(symbol)["is_etf"]:
        raise ValueError("tushare stock adjustment does not cover ETFs")
    end = providers._cn_now()
    start = end - timedelta(days=count * 7 if period == "weekly" else count * 31 if period == "monthly" else count * 2)

    ts_code = f"{symbol}.{_cn_code(symbol)[:2].upper()}"
    params = {
        "ts_code": ts_code,
        "start_date": start.strftime("%Y%m%d"),
        "end_date": end.strftime("%Y%m%d"),
    }
    prices = ["open", "high", "low", "close"]
    if period != "daily":
        params["freq"] = "week" if period == "weekly" else "month"
    fields = prices if period == "daily" else [f"{c}_qfq" for c in prices]

    api = "daily" if period == "daily" else "stk_week_month_adj"
    columns, items = providers._tushare(api, params, ",".join(["trade_date", *fields, "vol", "amount", "pct_chg"]))
    df = pd.DataFrame(items, columns=columns)
    if not set(fields).issubset(df.columns):
        raise ValueError("tushare returned incomplete adjusted prices")
    df[fields] = df[fields].apply(pd.to_numeric, errors="coerce")
    if period == "daily":
        columns, items = providers._tushare(
            "adj_factor", params, "trade_date,adj_factor", "tushare returned no adjustment factors"
        )
        factors = pd.DataFrame(items, columns=columns)
        factors["adj_factor"] = pd.to_numeric(factors["adj_factor"], errors="coerce")
        if not (factors["adj_factor"].gt(0) & factors["adj_factor"].lt(float("inf"))).all():
            raise ValueError("tushare returned invalid adjustment factors")
        latest_factor = factors.sort_values("trade_date").iloc[-1]["adj_factor"]
        df = df.merge(factors, on="trade_date", how="left", validate="one_to_one")
        if df["adj_factor"].isna().any():
            raise ValueError("tushare adjustment factors missing for price dates")
        df["adjustment_factor"] = df["adj_factor"] / latest_factor
        df[prices] = df[prices].mul(df["adj_factor"] / latest_factor, axis=0)
    else:
        df = df.drop(columns=prices, errors="ignore")
        df = df.rename(columns={f"{c}_qfq": c for c in prices})
    if not df[prices].abs().lt(float("inf")).all().all():
        raise ValueError("tushare returned invalid adjusted prices")
    df["trade_date"] = pd.to_datetime(df["trade_date"], format="%Y%m%d")
    if "amount" in df.columns:
        df["amount"] = pd.to_numeric(df["amount"], errors="coerce") * 1000
    col_map = {"trade_date": "date", "vol": "volume", "amount": "turnover", "pct_chg": "change_pct"}
    df = df.rename(columns=col_map)
    df = df.sort_values("date")
    if "volume" in df.columns:
        df["volume"] = pd.to_numeric(df["volume"], errors="coerce")
    keep = [
        c
        for c in ["date", "open", "high", "low", "close", "volume", "turnover", "change_pct", "adjustment_factor"]
        if c in df.columns
    ]
    df = df[keep].tail(count)
    return [providers._clean_row(r) for r in df.to_dict("records")]


def _kline_yfinance(symbol: str, period: str, count: int) -> list:
    import yfinance as yf

    period_map = {"daily": "1d", "weekly": "1wk", "monthly": "1mo"}
    days = count * 2 if period == "daily" else count * 10 if period == "weekly" else count * 35
    start = (datetime.now() - timedelta(days=days)).strftime("%Y-%m-%d")

    # The regional catalog lists price indices. Their published levels exclude reinvested dividends.
    price_index = symbol.strip().upper() in _INDEX_MARKETS
    df = yf.download(
        providers._yf_hk_symbol(symbol),
        start=start,
        interval=period_map.get(period, "1d"),
        progress=False,
        auto_adjust=not price_index,
    )
    if df.empty:
        raise ValueError(f"yfinance returned empty data for {symbol}")
    df = df.reset_index()
    if isinstance(df.columns, __import__("pandas").MultiIndex):
        df.columns = [c[0] if isinstance(c, tuple) else c for c in df.columns]
    col_map = {
        "Date": "date",
        "Datetime": "date",
        "Open": "open",
        "High": "high",
        "Low": "low",
        "Close": "close",
        "Volume": "volume",
    }
    df = df.rename(columns=col_map)
    keep = [c for c in ["date", "open", "high", "low", "close", "volume"] if c in df.columns]
    df = df[keep].tail(count)
    if price_index:
        df = df.assign(adjusted="none")
    return [providers._clean_row(r) for r in df.to_dict("records")]


def _kline_finnhub(symbol: str, period: str, count: int) -> list:

    api_key = os.environ.get("FINNHUB_API_KEY")
    if not api_key:
        raise ValueError("FINNHUB_API_KEY not set")
    import finnhub

    client = finnhub.Client(api_key=api_key)
    resolution_map = {"daily": "D", "weekly": "W", "monthly": "M"}
    resolution = resolution_map.get(period, "D")
    days = count * 2 if period == "daily" else count * 10 if period == "weekly" else count * 35
    end = int(datetime.now().timestamp())
    start = int((datetime.now() - timedelta(days=days)).timestamp())
    candles = client.stock_candles(providers._hk_ticker(symbol), resolution, start, end)
    if candles.get("s") != "ok" or not candles.get("c"):
        raise ValueError(f"finnhub returned no data for {symbol}")
    rows = []
    for i in range(len(candles["c"])):
        rows.append(
            providers._clean_row(
                {
                    "date": datetime.fromtimestamp(candles["t"][i], timezone.utc).strftime("%Y-%m-%d"),
                    "open": candles["o"][i],
                    "high": candles["h"][i],
                    "low": candles["l"][i],
                    "close": candles["c"][i],
                    "volume": candles["v"][i],
                }
            )
        )
    return rows[-count:]


def _kline_longbridge(symbol: str, period: str, count: int) -> list:
    """Longbridge kline via longport SDK. Requires LONGBRIDGE_* env vars."""

    app_key = os.environ.get("LONGBRIDGE_APP_KEY")
    app_secret = os.environ.get("LONGBRIDGE_APP_SECRET")
    access_token = os.environ.get("LONGBRIDGE_ACCESS_TOKEN")
    if not all([app_key, app_secret, access_token]):
        raise ValueError("LONGBRIDGE credentials not set (APP_KEY/APP_SECRET/ACCESS_TOKEN)")

    from longport.openapi import AdjustType, Config, Period, QuoteContext

    config = Config(app_key=app_key, app_secret=app_secret, access_token=access_token)
    ctx = QuoteContext(config)

    period_map = {"daily": Period.Day, "weekly": Period.Week, "monthly": Period.Month}

    candlesticks = ctx.candlesticks(symbol, period_map.get(period, Period.Day), count, AdjustType.ForwardAdj)
    if not candlesticks:
        raise ValueError(f"longbridge returned no kline for {symbol}")

    rows = []
    for c in candlesticks:
        rows.append(
            providers._clean_row(
                {
                    "date": str(c.timestamp)[:10],
                    "open": float(c.open),
                    "high": float(c.high),
                    "low": float(c.low),
                    "close": float(c.close),
                    "volume": int(c.volume),
                    "turnover": float(c.turnover) if c.turnover else None,
                }
            )
        )
    return rows[-count:]


def _kline_alphavantage(symbol: str, period: str, count: int) -> list:
    """Alpha Vantage kline. US stocks only. Requires ALPHAVANTAGE_API_KEY."""

    api_key = os.environ.get("ALPHAVANTAGE_API_KEY")
    if not api_key:
        raise ValueError("ALPHAVANTAGE_API_KEY not set")

    fn_map = {
        "daily": "TIME_SERIES_DAILY_ADJUSTED",
        "weekly": "TIME_SERIES_WEEKLY_ADJUSTED",
        "monthly": "TIME_SERIES_MONTHLY_ADJUSTED",
    }
    ts_key_map = {
        "daily": "Time Series (Daily)",
        "weekly": "Weekly Adjusted Time Series",
        "monthly": "Monthly Adjusted Time Series",
    }

    resp = http_get(
        "https://www.alphavantage.co/query",
        params={
            "function": fn_map.get(period, fn_map["daily"]),
            "symbol": symbol,
            "apikey": api_key,
            "outputsize": "full" if count > 100 else "compact",
        },
        timeout=20,
    )
    data = resp.json()
    ts_key = ts_key_map.get(period, ts_key_map["daily"])
    ts = data.get(ts_key)
    if not ts:
        raise ValueError(f"alphavantage returned no data for {symbol}")

    rows = []
    for date_str, vals in sorted(ts.items()):
        close = float(vals["4. close"])
        adjusted = float(vals.get("5. adjusted close", "nan"))
        if not math.isfinite(close) or not math.isfinite(adjusted) or close <= 0 or adjusted <= 0:
            raise ValueError("alphavantage returned invalid adjustment prices")
        factor = adjusted / close
        rows.append(
            providers._clean_row(
                {
                    "date": date_str,
                    "open": float(vals["1. open"]) * factor,
                    "high": float(vals["2. high"]) * factor,
                    "low": float(vals["3. low"]) * factor,
                    "close": adjusted,
                    "adjustment_factor": factor,
                    "volume": int(vals.get("6. volume", vals.get("5. volume", 0))),
                }
            )
        )
    return rows[-count:]


def kline_yf(symbol: str, period: str, count: int, evidence: bool = False) -> list:
    """HK/US/JP/KR/TW kline; see providers._yf_failover for the chain."""
    if symbol.upper() in _TENCENT_HK_INDEX:
        with socket_timeout(25):
            sources = [("tencent", lambda: _kline_tencent(symbol, period, count))]
            return providers._failover(sources, label=f"kline_hk_index:{symbol}", evidence=evidence)
    return providers._yf_failover(
        symbol,
        lambda: _kline_yfinance(symbol, period, count),
        lambda: _kline_tencent(symbol, period, count),
        lambda: _kline_finnhub(symbol, period, count),
        lambda: _kline_longbridge(symbol, period, count),
        lambda: _kline_alphavantage(symbol, period, count),
        label=f"kline:{symbol}",
        evidence=evidence,
    )


def _kline_count(value: str) -> int:
    # Keep invalid counts in the JSON error path instead of argparse's usage text.
    try:
        return int(re.sub(r"\.0+$", "", value))
    except ValueError:
        return 0


def cmd_kline(args):
    if args.count <= 0:
        return {"error": "count must be a positive integer"}
    symbol = args.symbol.strip()
    market = detect_market(symbol)
    # Round counts up so 30/60/80/120/250-bar callers share one fetch; the last intraday bar may be up to 60 s stale.
    bucket = next((b for b in (60, 120, 250) if args.count <= b), args.count)

    def fetch():
        if market == "A":
            data = kline_a(symbol, args.period, bucket, evidence=True)
            if data:
                adjusted = "none" if _A_INDEX_RE.fullmatch(symbol) else "qfq"
                data = [dict(row, adjusted=adjusted) for row in data]
            return data
        return kline_yf(symbol, args.period, bucket, evidence=True)

    try:
        data = cached(f"kline:v2:{symbol}:{args.period}:{bucket}", 60, fetch)
        return data[-args.count :] if isinstance(data, list) else data
    except Exception as e:
        return {"error": error_message(e)}
