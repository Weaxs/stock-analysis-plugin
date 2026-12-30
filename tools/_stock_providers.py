"""Shared market data providers, retry policy and source selection."""

import contextlib
import contextvars
import json
import math
import os
import re
import threading
import time
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from _cache import CACHE_DIR, atomic_write
from _stock_codes import (
    _A_PREFIXED_RE,
    _US_CLASS_SHARE_RE,
    _cn_code,
    detect_market,
    hk_code,
    normalize_stock_code,
    require_hk_code,
)
from _subproc import http_get, http_post, scrub_secrets
from trading_calendar import market_now

# Chains that get sticky ordering: the CN free-source chains, where failures are
# typically chronic (regional blocking / rate-limiting — eastmoney is the primary
# leg of most of them). The yf chains (`kline:`/`quote:`) are
# excluded on purpose — their failures are usually transient yfinance blips, and
# stickiness would let one blip degrade HK/US quote richness (finnhub has no
# name/market_cap/pe/pb) for the whole TTL.
_STICKY_CHAINS = {
    "kline_a",
    "quote_a",
    "snapshot_a",
    "sector_constituents",
    "sina",
    "sector_rankings",
    "dragon_tiger",
    "hot_stocks",
}


class _QuoteMissing(ValueError):
    """The provider answered but has no quote for this code."""


class _ExchangeQuoteMissing(RuntimeError):
    """All attempted providers explicitly reported no quote."""


def _valid_quote_price(price) -> bool:
    return type(price) in (int, float) and math.isfinite(price) and price > 0


def _failover(sources: list, label: str, evidence: bool = False, *, require_price: bool = False):
    """Return first truthy result or aggregate errors, preserving unanimous quote misses.

    Sticky ordering (issue #25): for chains in _STICKY_CHAINS (keyed by the label
    before ":"), the last winning source is tried first next time; the rest keep
    their declared order. Persisted via the sector disk cache below (tempdir, 24h
    TTL), so it survives across the one-process-per-CLI-call host model; a stale
    entry costs one failed attempt, then the new winner replaces it (self-healing).
    """
    primary = sources[0][0] if sources else None
    chain = label.split(":", 1)[0]
    sticky = None
    if chain in _STICKY_CHAINS:
        sticky = _disk_cache_get(f"sticky-{chain}")
        if sticky:
            # Single-symbol A quotes always try Tencent first; sticky only reorders the fallbacks behind it.
            first = "tencent" if chain == "quote_a" else sticky
            sources = sorted(sources, key=lambda s: (s[0] != first, s[0] != sticky))
    errors = []
    failed_names = []
    misses = 0
    for name, fn in sources:
        try:
            result = fn()
            if require_price and (not isinstance(result, dict) or not _valid_quote_price(result.get("price"))):
                raise ValueError("Invalid quote price")
            if result:
                if chain in _STICKY_CHAINS and name != sticky:
                    _disk_cache_set(f"sticky-{chain}", name)
                if evidence:
                    fetched_at = datetime.now(timezone.utc).isoformat()
                    rows = result if isinstance(result, list) else [result]
                    used_backup = bool(failed_names) or (primary is not None and name != primary)
                    if failed_names:
                        fallback_reason = f"primary source(s) {', '.join(failed_names)} unavailable; used {name}"
                    elif used_backup:
                        fallback_reason = f"sticky backup source {name} used instead of primary {primary}"
                    else:
                        fallback_reason = None
                    for row in rows:
                        if not isinstance(row, dict) or "error" in row:
                            continue
                        row.update(source=name, fetched_at=fetched_at)
                        row.setdefault("data_as_of", row.get("date"))
                        if used_backup:
                            row.setdefault("fallback_used", True)
                            row.setdefault("fallback_reason", fallback_reason)
                        if chain.startswith("kline"):
                            row.setdefault(
                                "adjusted",
                                {"yfinance": "total_return", "alphavantage": "total_return", "longbridge": "qfq"}.get(
                                    name, "unknown"
                                ),
                            )
                return result
            failed_names.append(name)
        except Exception as e:
            failed_names.append(name)
            misses += isinstance(e, _QuoteMissing)
            # Bound each provider's message before joining: cmd handlers run the
            # aggregate through error_message (300-char cap), so an unbounded first
            # error would truncate away the later providers' diagnostics entirely.
            detail = scrub_secrets(str(e))
            if len(detail) > 140:
                detail = detail[:137] + "..."
            errors.append(f"{name}: {type(e).__name__}: {detail}")
    if errors:
        error_type = _ExchangeQuoteMissing if misses == len(sources) else RuntimeError
        raise error_type(f"{label}: {'; '.join(errors)}")
    return None


def _akshare_retry(fn, *args, retries=2, delay=1, **kwargs):
    for attempt in range(retries + 1):
        try:
            return fn(*args, **kwargs)
        except Exception as exc:
            from requests.exceptions import ChunkedEncodingError, HTTPError, Timeout
            from requests.exceptions import ConnectionError as RequestsConnectionError
            from requests.exceptions import JSONDecodeError as RequestsJSONDecodeError

            transport_errors = (
                ConnectionError,
                TimeoutError,
                RequestsConnectionError,
                Timeout,
                ChunkedEncodingError,
                RequestsJSONDecodeError,
                json.JSONDecodeError,
            )
            http_errors = (HTTPError,)
            if type(exc).__module__.startswith("curl_cffi."):
                from curl_cffi.requests.exceptions import ConnectionError as CurlConnectionError
                from curl_cffi.requests.exceptions import HTTPError as CurlHTTPError
                from curl_cffi.requests.exceptions import Timeout as CurlTimeout

                transport_errors += (CurlConnectionError, CurlTimeout)
                http_errors += (CurlHTTPError,)
            transient = isinstance(exc, transport_errors)
            if isinstance(exc, http_errors):
                status = getattr(exc.response, "status_code", None)
                transient = status in (408, 429) or isinstance(status, int) and 500 <= status < 600
            if type(exc).__module__.startswith("yfinance."):
                from yfinance import exceptions as yf_errors

                transient = isinstance(exc, getattr(yf_errors, "YFRateLimitError", ()))
            if not transient or attempt == retries:
                raise
            time.sleep(delay)


def _to_baostock_code(symbol: str) -> str:
    code = _cn_code(symbol)
    return f"{code[:2]}.{code[2:]}"


def _kline_efinance(symbol: str, period: str, count: int) -> list:
    import efinance as ef

    freq_map = {"daily": 101, "weekly": 102, "monthly": 103}
    df = ef.stock.get_quote_history(symbol, klt=freq_map.get(period, 101), fqt=1)
    if df is None or df.empty:
        raise ValueError("efinance returned empty data")
    col_map = {
        "日期": "date",
        "开盘": "open",
        "收盘": "close",
        "最高": "high",
        "最低": "low",
        "成交量": "volume",
        "成交额": "turnover",
        "振幅": "amplitude",
        "涨跌幅": "change_pct",
        "换手率": "turnover_rate",
    }
    df = df.rename(columns=col_map)
    for c in ["open", "high", "low", "close", "volume"]:
        if c in df.columns:
            df[c] = __import__("pandas").to_numeric(df[c], errors="coerce")
    keep = [
        c
        for c in ["date", "open", "high", "low", "close", "volume", "turnover", "change_pct", "turnover_rate"]
        if c in df.columns
    ]
    df = df[keep].tail(count)
    return [_clean_row(r) for r in df.to_dict("records")]


_BAOSTOCK_LOCK = threading.Lock()


def _kline_baostock(symbol: str, period: str, count: int) -> list:
    import baostock as bs
    import pandas as pd
    from _inproc import silence_thread_stdout

    freq_map = {"daily": "d", "weekly": "w", "monthly": "m"}
    end = _cn_now()
    start = end - timedelta(days=count * 7 if period == "weekly" else count * 31 if period == "monthly" else count * 2)
    # baostock login/logout print status lines to stdout — silence only this thread's stdout
    # so concurrent or timed-out calls never hijack another thread's JSON output stream.
    # One global baostock session per process: `klines` threads must not interleave login/query/logout.
    with _BAOSTOCK_LOCK:
        with silence_thread_stdout():
            bs.login()
        try:
            rs = bs.query_history_k_data_plus(
                _to_baostock_code(symbol),
                "date,open,high,low,close,volume,amount,pctChg",
                start_date=start.strftime("%Y-%m-%d"),
                end_date=end.strftime("%Y-%m-%d"),
                frequency=freq_map.get(period, "d"),
                adjustflag="2",
            )
            rows = []
            while (rs.error_code == "0") and rs.next():
                rows.append(rs.get_row_data())
            df = pd.DataFrame(rows, columns=rs.fields)
        finally:
            with silence_thread_stdout():
                bs.logout()
    if df.empty:
        raise ValueError("baostock returned empty data")
    col_map = {"amount": "turnover", "pctChg": "change_pct"}
    df = df.rename(columns=col_map)
    for c in ["open", "high", "low", "close", "volume"]:
        if c in df.columns:
            df[c] = pd.to_numeric(df[c], errors="coerce")
    df["volume"] /= 100  # Baostock uses shares; the A-share CLI contract uses lots.
    keep = [c for c in ["date", "open", "high", "low", "close", "volume", "turnover", "change_pct"] if c in df.columns]
    df = df[keep].tail(count)
    return [_clean_row(r) for r in df.to_dict("records")]


def _parse_float(value):
    """Provider string field → float; empty/garbage → None (never raises)."""
    if isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError, OverflowError):
        return None


def _quote_time(value: str, fmt: str, tz=timezone(timedelta(hours=8))) -> str | None:
    try:
        return datetime.strptime(value, fmt).replace(tzinfo=tz).isoformat()
    except ValueError:
        return None


def _tencent_payload_row(f: list, symbol: str) -> dict:
    """Build the quote row from one Tencent `~`-separated payload (already split).
    Used by _quote_tencent and the cn-indices batch fallback."""
    f += [""] * (50 - len(f))  # pad optional tail fields (pe/pb/market_cap/volume_ratio…) on short payloads
    market = detect_market(symbol)
    foreign = market in ("HK", "US")  # HK and US share currency-unit turnover and lack the A-share ratio fields
    turnover = _parse_float(f[37])
    market_cap = _parse_float(f[45])
    if market == "US":
        as_of = _quote_time(f[30], "%Y-%m-%d %H:%M:%S", ZoneInfo("America/New_York"))
    else:
        as_of = _quote_time(f[30], "%Y/%m/%d %H:%M:%S" if foreign else "%Y%m%d%H%M%S")
    return {
        "symbol": symbol,
        "name": f[1],
        "price": _parse_float(f[3]),
        "change": _parse_float(f[31]),
        "change_pct": _parse_float(f[32]),
        "volume": _parse_float(f[6]),  # A: 手; HK: shares, same as yfinance
        "turnover": turnover * (1 if foreign else 1e4) if turnover is not None else None,
        "high": _parse_float(f[33]),
        "low": _parse_float(f[34]),
        "open": _parse_float(f[5]),
        "prev_close": _parse_float(f[4]),
        "market_cap": market_cap * 1e8 if market_cap is not None else None,
        "pe": _parse_float(f[39]),
        "pe_basis": "unknown",
        # Tencent's HK map labels f[47] DY and f[49] WK52_Low, and US f[46] is the English name.
        "pb": None if foreign else _parse_float(f[46]),
        "turnover_rate": None if foreign else _parse_float(f[38]),
        "volume_ratio": None if foreign else _parse_float(f[49]),
        "amplitude": _parse_float(f[43]),
        "data_as_of": as_of,
    }


def _tencent_raw(codes: str) -> bytes:
    resp = http_get(f"https://qt.gtimg.cn/q={codes}", timeout=10)
    resp.raise_for_status()
    return resp.content


def _tencent_batch_fields(codes: list[str]) -> dict[str, list[str]]:
    body = _tencent_raw(",".join(codes))
    quotes = {}
    for part in body.decode("gbk", errors="replace").split(";"):
        name, _, payload = part.strip().partition('="')
        fields = payload.rstrip('"').split("~")
        if name.startswith("v_") and len(fields) > 37:
            quotes[name[2:]] = fields
    if not quotes and body.strip() != b'v_pv_none_match="1";':
        raise ConnectionError("invalid Tencent batch quote response")
    return quotes


def _sanitize(obj):
    """Convert pandas types to JSON-serializable Python types."""
    import numpy as np
    import pandas as pd

    if obj is pd.NA:
        return None
    if isinstance(obj, (pd.Timestamp, datetime, date)):
        return None if pd.isna(obj) else obj.strftime("%Y-%m-%d")
    if isinstance(obj, (np.integer,)):
        return int(obj)
    if isinstance(obj, (np.floating,)):
        return round(float(obj), 4) if np.isfinite(obj) else None
    if isinstance(obj, (np.bool_,)):
        return bool(obj)
    if isinstance(obj, float):
        return round(obj, 4) if np.isfinite(obj) else None
    return obj


def _cn_now() -> datetime:
    return market_now("CN")


def _clean_row(d: dict) -> dict:
    return {k: _sanitize(v) for k, v in d.items()}


def _has_text(value) -> bool:
    return isinstance(value, str) and value.strip() not in {"", "-", "--"}


def _kline_akshare(symbol: str, period: str, count: int) -> list:
    import akshare as ak

    period_map = {"daily": "daily", "weekly": "weekly", "monthly": "monthly"}
    end = _cn_now()
    start = end - timedelta(days=count * 7 if period == "weekly" else count * 31 if period == "monthly" else count * 2)

    # ETFs (51/52/56/58/15/16/18xxxx) are not covered by stock_zh_a_hist.
    # akshare 1.20.44-1.20.46 renamed several APIs; py3.10 stays below 1.20.40 with the old names.
    hist_fn = (
        ak.fund_etf_hist_em
        if normalize_stock_code(symbol)["is_etf"]
        else getattr(ak, "stock_zh_a_hist_em", None) or ak.stock_zh_a_hist
    )
    df = _akshare_retry(
        hist_fn,
        symbol=symbol,
        period=period_map.get(period, "daily"),
        start_date=start.strftime("%Y%m%d"),
        end_date=end.strftime("%Y%m%d"),
        adjust="qfq",
    )
    col_map = {
        "日期": "date",
        "开盘": "open",
        "收盘": "close",
        "最高": "high",
        "最低": "low",
        "成交量": "volume",
        "成交额": "turnover",
        "振幅": "amplitude",
        "涨跌幅": "change_pct",
        "涨跌额": "change",
        "换手率": "turnover_rate",
    }
    df = df.rename(columns=col_map)
    keep = [
        c
        for c in ["date", "open", "high", "low", "close", "volume", "turnover", "change_pct", "turnover_rate"]
        if c in df.columns
    ]
    df = df[keep].tail(count)
    return [_clean_row(r) for r in df.to_dict("records")]


def _tushare(api_name: str, params: dict, fields: str | None = None, error: str = "tushare returned no data"):
    """POST one tushare HTTP API call; returns (fields, items) or raises a safe error."""

    token = os.environ.get("TUSHARE_TOKEN")
    if not token:
        raise ValueError("TUSHARE_TOKEN not set")
    body = {"api_name": api_name, "token": token, "params": params}
    if fields:
        body["fields"] = fields
    data = http_post("https://api.tushare.pro", json=body, timeout=15).json()
    if data.get("code") != 0 or not data.get("data", {}).get("items"):
        raise ValueError(error)
    return data["data"]["fields"], data["data"]["items"]


# Eastmoney answers per-code (ulist), ranked-page (clist) and server-filtered (datacenter)
# queries, so no caller needs a whole-market spot table to read a few rows.
_EM_HEADERS = {"User-Agent": "Mozilla/5.0"}
_EM_PUSH2 = "https://push2.eastmoney.com/api/qt"
_EM_DATACENTER = "https://datacenter-web.eastmoney.com/api/data/v1/get"
_EM_FS = {
    "A": "m:0+t:6,m:0+t:80,m:1+t:2,m:1+t:23,m:0+t:81+s:2048",
    "HK": "m:128+t:3,m:128+t:4,m:128+t:1,m:128+t:2",
    "US": "m:105,m:106,m:107",
}
_EM_PAGE = 100  # clist caps pz at 100 rows


def _get_json(url: str, params: dict) -> dict:
    """GET an eastmoney JSON API; relative paths are push2 qt endpoints."""
    url = url if "://" in url else f"{_EM_PUSH2}/{url}"
    resp = http_get(url, params=params, headers=_EM_HEADERS, timeout=10)
    resp.raise_for_status()
    return resp.json()


def _eastmoney_data(body: dict, label: str):
    if not isinstance(body, dict) or body.get("rc") not in (None, 0, "0"):
        raise ValueError(f"Eastmoney {label} unavailable")
    return body.get("data")


def _em_secid(symbol: str) -> str:
    code = _cn_code(symbol)
    return f"{1 if code[:2] == 'sh' else 0}.{code[2:]}"


def _em_ulist(secids: list, fields: str) -> list:
    body = _get_json("ulist.np/get", {"fltt": 2, "invt": 2, "secids": ",".join(secids), "fields": fields})
    return (_eastmoney_data(body, "quote list") or {}).get("diff") or []


def _em_clist(market: str, fid: str, fields: str, page: int = 1, size: int = _EM_PAGE, desc: bool = True):
    """One ranked page of a market list → (universe total, rows); pn is a page index of size pz."""
    params = {"np": 1, "fltt": 2, "invt": 2, "fs": _EM_FS[market], "fid": fid, "po": int(desc), "pn": page, "pz": size}
    body = _get_json("clist/get", {**params, "fields": fields})
    data = _eastmoney_data(body, "ranked list")
    if market == "A" and fid == "f3":  # The breadth consumers distinguish failed fields from empty ones.
        total_value = _parse_float(data.get("total")) if isinstance(data, dict) else None
        if total_value is None or not total_value.is_integer() or total_value < 0:
            raise ValueError("Eastmoney A-share change ranks unavailable")
        rows = data.get("diff")
        reported_total = int(total_value)
        if rows is None and reported_total == 0:
            rows = []
        expected_count = min(size, max(0, reported_total - (page - 1) * size))
        if not isinstance(rows, list) or len(rows) != expected_count:
            raise ValueError("incomplete Eastmoney A-share change ranks")
        needs_symbol = "f12" in fields.split(",")
        for row in rows:
            if not isinstance(row, dict) or (needs_symbol and not row.get("f12")):
                raise ValueError("invalid Eastmoney A-share change rank")
            raw_change = row.get("f3")
            change = _parse_float(raw_change)
            if raw_change != "-" and (change is None or not math.isfinite(change)):
                raise ValueError("invalid Eastmoney A-share change rank")
        return reported_total, rows
    data = data or {}
    return int(data.get("total") or 0), data.get("diff") or []


def _em_datacenter(report: str, filter_: str, sort: str, size: int, order: str = "-1", url: str = _EM_DATACENTER):
    """One server-filtered datacenter page → (match count, rows); no match is an empty page."""
    body = _get_json(
        url,
        {
            "reportName": report,
            "columns": "ALL",
            "filter": filter_,
            "sortColumns": sort,
            "sortTypes": order,
            "pageSize": size,
            "pageNumber": 1,
            "source": "WEB",
            "client": "WEB",
        },
    )
    if body.get("result") is None:
        if body.get("code") == 9201:  # 返回数据为空
            return 0, []
        raise ValueError(f"eastmoney {report} unavailable")
    return int(body["result"].get("count") or 0), body["result"].get("data") or []


_TV_STOCK_TYPE = {"left": "type", "operation": "equal", "right": "stock"}


# Global primary listings omit some HKD counters, including HSBC and CCB.
_TV_HK_STOCK_FILTERS = [_TV_STOCK_TYPE, {"left": "currency", "operation": "equal", "right": "HKD"}]


def _tradingview_scan(region: str, body: dict) -> dict:
    resp = http_post(f"https://scanner.tradingview.com/{region}/scan", json=body, timeout=15)
    resp.raise_for_status()
    return resp.json()


def normalize_us_symbol(value) -> str:
    symbol = str(value).strip().upper()
    symbol = re.sub(r"^(?:105|106|107)[.]", "", symbol)
    symbol = re.sub(r"[.](?:OQ|N|A)$", "", symbol)
    return re.sub(r"[._]", "-", symbol)  # Eastmoney writes class shares as BRK_B; yfinance wants BRK-B


def _cn_indices_tencent(codes: list[str]) -> dict:
    """Fetch missing CN index prices in one batch."""
    quotes = {}
    for code, fields in _tencent_batch_fields(codes).items():
        if code in codes and _valid_quote_price(_parse_float(fields[3])):
            row = _tencent_payload_row(fields, code)
            keys = (
                "name",
                "price",
                "change",
                "change_pct",
                "volume",
                "turnover",
                "high",
                "low",
                "open",
                "prev_close",
                "data_as_of",
            )
            quotes[code] = {key: row[key] for key in keys}
    return quotes


def _sourced(name: str, fn):
    """Failover leg wrapper: tag each returned row with the provider name, so the
    caller can tell which source won (_failover returns only the result)."""

    def run():
        rows = fn()
        for r in rows:
            r["source"] = name
        return rows

    return name, run


# Small routing state (24h TTL) beside the user-private slow-data cache: sticky failover
# winners (`sticky-`, see _failover) and per-leg outage markers (`resolve-down-`).
_DATA_CACHE_DIR = CACHE_DIR / "state"
_DATA_CACHE_TTL = 24 * 3600


def _disk_cache_get(key: str):
    try:
        path = _DATA_CACHE_DIR / f"{key}.json"
        if path.exists() and time.time() - path.stat().st_mtime < _DATA_CACHE_TTL:
            return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        pass
    return None


def _disk_cache_set(key: str, data):
    try:
        with atomic_write(_DATA_CACHE_DIR / f"{key}.json") as stream:
            json.dump(data, stream, ensure_ascii=False, allow_nan=False)
    except (OSError, ValueError, TypeError):
        pass


def _hk_ticker(symbol: str, suffix: str = "") -> str:
    """Yahoo and Finnhub use at least four digits: 00700 → 0700, 10700 stays unchanged."""
    code = hk_code(symbol)
    return code.removeprefix("0") + suffix if code else symbol


def _yf_hk_symbol(symbol: str) -> str:
    symbol = symbol.strip()
    if _US_CLASS_SHARE_RE.fullmatch(symbol):
        return symbol.upper().replace(".", "-")
    return _hk_ticker(symbol, ".HK")


def _gbk_var_payload(content: bytes) -> str:
    """Extract the quoted payload from a GBK `v_sh600519="..."` / `var hq_str_...="..."` body."""
    return content.decode("gbk", errors="replace").split('="', 1)[-1].rsplit('"', 1)[0]


def _unix_quote_time(value) -> str | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
        with contextlib.suppress(ValueError, OverflowError, OSError):
            return datetime.fromtimestamp(value, timezone.utc).isoformat()
    return None


def _tencent_hk_code(symbol: str) -> str:
    return f"hk{require_hk_code(symbol)}"


def _tencent_us_code(symbol: str) -> str:
    """Tencent spells class shares with a dot (BRK.B) where Yahoo uses a dash (BRK-B)."""
    if not re.fullmatch(r"[A-Za-z]{1,6}(?:[.-][A-Za-z])?", symbol):
        raise ValueError(f"invalid US symbol: {symbol}")
    return "us" + symbol.upper().replace("-", ".")


_TENCENT_PREFETCH: contextvars.ContextVar[tuple[frozenset[str], object] | None] = contextvars.ContextVar(
    "tencent_prefetch", default=None
)


def _tencent_fields(code: str) -> list:
    prefetch = _TENCENT_PREFETCH.get()
    if prefetch is not None:
        codes, resolve = prefetch
        if code in codes:
            prefetched = resolve()
            if prefetched is not None and code in prefetched:
                return list(prefetched[code])
    body = _tencent_raw(code)
    if _A_PREFIXED_RE.fullmatch(code) and body.strip() == b'v_pv_none_match="1";':
        raise _QuoteMissing(f"tencent returned no quote for {code}")
    return _gbk_var_payload(body).split("~")


def _yf_failover(
    symbol: str,
    yfinance,
    tencent,
    finnhub,
    longbridge,
    alphavantage,
    label: str,
    evidence: bool = False,
    *,
    require_price: bool = False,
):
    """Shared HK/US/JP/KR/TW failover chain. HK: yfinance → tencent → finnhub → longbridge;
    US: yfinance → finnhub → longbridge → tencent → alphavantage; JP/KR/TW: yfinance only.

    Keyless Tencent backs up HK first (finnhub's free tier has no HK). For US, configured
    keyed sources go first and Tencent precedes alphavantage to spare its 25 calls/day.
    Each provider is a zero-arg callable; callers bind their own symbol/period/count.
    """
    market = detect_market(symbol)
    sources = [("yfinance", yfinance)]
    if market == "HK":
        sources += [("tencent", tencent), ("finnhub", finnhub), ("longbridge", longbridge)]
    elif market == "US":
        sources += [
            ("finnhub", finnhub),
            ("longbridge", longbridge),
            ("tencent", tencent),
            ("alphavantage", alphavantage),
        ]
    return _failover(sources, label=label, evidence=evidence, require_price=require_price)


def _yahoo_price(info: dict) -> float:
    for field in ("regularMarketPrice", "currentPrice"):
        price = _sanitize(info.get(field))
        if _valid_quote_price(price):
            return price
    raise ValueError("No data for quote price")


_EM_CODETABLE = "https://search-codetable.eastmoney.com/codetable/search/web"


def _em_codetable(keyword: str, count: int) -> list:
    """Eastmoney code-table search rows (stocks, funds, indices and BK boards) matching a keyword."""
    params = {"keyword": keyword, "pageIndex": 1, "pageSize": count, "client": "web", "clientType": "webSuggest"}
    body = _get_json(_EM_CODETABLE, {**params, "clientVersion": "lastest"})
    if str(body.get("code")) != "0":
        raise ValueError("eastmoney search unavailable")
    return body.get("result") or []
