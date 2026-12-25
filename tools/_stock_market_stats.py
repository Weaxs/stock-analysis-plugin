"""Market breadth and summary statistics (A-share / HK / US) extracted from stock_data."""

import math
import re
import sys
from datetime import date, datetime
from zoneinfo import ZoneInfo

from _subproc import error_message, socket_timeout


def _sd():
    mod = sys.modules.get("tools.stock_data") or sys.modules.get("stock_data")
    if mod is None:
        import stock_data as mod
    return mod


def _clist_symbol(market: str, code) -> str:
    code = str(code)
    if market == "HK":
        if not re.fullmatch(r"[0-9]{1,5}", code) or not int(code):
            raise ValueError("invalid HK equity symbol")
        return f"{code.zfill(5)}.HK"
    return _sd().normalize_us_symbol(code) if market == "US" else code


def _clist_change(market: str, item: dict) -> float | None:
    raw = item.get("f3")
    change = _sd()._parse_float(raw)
    if market == "HK" and raw != "-" and (change is None or not math.isfinite(change)):
        raise ValueError("invalid Eastmoney HK change")
    return change


def _clist_change_at(market: str, rank: int, desc: bool = True):
    _, rows = _sd()._em_clist(market, "f3", "f3", page=rank, size=1, desc=desc)
    if market == "HK" and len(rows) != 1:
        raise ValueError("Eastmoney HK change rank unavailable")
    return _clist_change(market, rows[0]) if rows else None


def _leading_count(market: str, total: int, desc: bool) -> int:
    """Ranks with a strictly positive (desc) / negative (asc) change, by binary search over single-row pages."""
    lo, hi = 0, total
    while lo < hi:
        mid = (lo + hi + 1) // 2
        change = _clist_change_at(market, mid, desc) or 0
        if change > 0 if desc else change < 0:
            lo = mid
        else:
            hi = mid - 1
    return lo


def _movers(market: str, desc: bool) -> tuple:
    total, rows = _sd()._em_clist(market, "f3", "f12,f14,f3", size=5, desc=desc)
    if market == "HK" and (not total or len(rows) != min(5, total)):
        raise ValueError("incomplete Eastmoney HK movers list")
    movers = [
        {"symbol": _clist_symbol(market, r.get("f12")), "name": r.get("f14"), "change_pct": _clist_change(market, r)}
        for r in rows
    ]
    return total, movers if desc else movers[::-1]  # losers keep the old order: least negative first


def _median_change(market: str, total: int, up: int, flat: int, counted: int):
    """Median of the counted stocks; unchanged and unquoted rows rank between gainers and losers."""
    if counted <= 0:
        return None
    k = (counted + 1) // 2
    if up < k <= up + flat:
        return 0.0
    if not total:
        return None
    return _clist_change_at(market, k if k <= up else k + total - counted)


_EM_LIMIT_POOL = {"ut": "7eea3edcaed734bea9cbfc24409ed989", "dpt": "wz.ztzt"}


def _limit_samples(endpoint: str, sort: str, trade_date: str) -> list:
    params = {**_EM_LIMIT_POOL, "Pageindex": 0, "pagesize": 5, "sort": sort, "date": trade_date}
    body = _sd()._get_json(f"https://push2ex.eastmoney.com/{endpoint}", params)
    data = _sd()._eastmoney_data(body, "limit samples")
    if "data" not in body:
        raise ValueError("Eastmoney limit samples unavailable")
    pool = [] if data is None else data.get("pool")
    reported_total = _sd()._parse_float(data.get("tc")) if data is not None else None
    if pool is None and reported_total == 0:
        pool = []
    if not isinstance(pool, list) or (not pool and reported_total is not None and reported_total > 0):
        raise ValueError("invalid Eastmoney limit samples")
    return [
        {
            "symbol": p.get("c"),
            "name": p.get("n"),
            "change_pct": _sd()._sanitize(round(p["zdp"], 2) if isinstance(p.get("zdp"), (int, float)) else None),
        }
        for p in pool
    ]


def _breadth_trade_date(value) -> str | None:
    # Eastmoney returns YYYYMMDD; LeGu embeds YYYY-MM-DD in display text.
    dates = re.findall(r"(?<!\d)(?:\d{4}-\d{2}-\d{2}|\d{8})(?!\d)", str(value))
    if len(dates) != 1:
        return None
    day = dates[0]
    if len(day) == 8:
        day = f"{day[:4]}-{day[4:6]}-{day[6:]}"
    try:
        return date.fromisoformat(day).isoformat()
    except ValueError:
        return None


_TENCENT_RANK_URL = "https://proxy.finance.qq.com/cgi/cgi-bin/rank/hs/getBoardRankList"
_A_TURNOVER_SECIDS = ["1.000001", "0.399001", "0.899050"]
_A_TURNOVER_TENCENT_CODES = ["sh000001", "sz399001", "bj899050"]


def _cn_quote_trade_date(value) -> str | None:
    if not isinstance(value, str):
        return None
    try:
        stamp = datetime.fromisoformat(value[:-1] + "+00:00" if value.endswith("Z") else value)
        if stamp.tzinfo is not None:
            stamp = stamp.astimezone(ZoneInfo("Asia/Shanghai"))
        return stamp.date().isoformat()
    except (ValueError, OverflowError):
        return None


def _a_total_turnover() -> tuple[float, str, list[str | None] | None]:
    """Three-market (SH/SZ/BJ) turnover in CNY: Eastmoney first, Tencent index batch backup."""
    try:
        index_rows = _sd()._em_ulist(_A_TURNOVER_SECIDS, "f6")
        if isinstance(index_rows, list):
            turnovers = [_sd()._parse_float(r.get("f6")) if isinstance(r, dict) else None for r in index_rows]
            if len(turnovers) == len(_A_TURNOVER_SECIDS) and all(
                value is not None and math.isfinite(value) for value in turnovers
            ):
                return round(sum(turnovers), 0), "eastmoney", None
    except Exception:
        pass
    quotes = _sd()._cn_indices_tencent(_A_TURNOVER_TENCENT_CODES)
    if not isinstance(quotes, dict):
        raise ValueError("A-share total turnover unavailable")
    turnovers = [_sd()._parse_float((quotes.get(code) or {}).get("turnover")) for code in _A_TURNOVER_TENCENT_CODES]
    if len(turnovers) == len(_A_TURNOVER_TENCENT_CODES) and all(
        value is not None and math.isfinite(value) for value in turnovers
    ):
        dates = [_cn_quote_trade_date((quotes.get(code) or {}).get("data_as_of")) for code in _A_TURNOVER_TENCENT_CODES]
        return round(sum(turnovers), 0), "tencent", dates
    raise ValueError("A-share total turnover unavailable")


def _tencent_a_rank(offset: int, count: int, desc: bool = True) -> tuple[int, list[dict]]:
    """Bounded A-share change-ranked slice from Tencent's board rank endpoint."""
    params = {
        "_appver": "11.17.0",
        "board_code": "aStock",
        "sort_type": "priceRatio",
        "direct": "down" if desc else "up",
        "offset": offset,
        "count": count,
    }
    body = _sd()._get_json(_TENCENT_RANK_URL, params)
    data = body.get("data") if isinstance(body, dict) else None
    if not isinstance(body, dict) or body.get("code") not in (None, 0, "0") or not isinstance(data, dict):
        raise ValueError("Tencent A-share rank unavailable")
    total_value = _sd()._parse_float(data.get("total"))
    if total_value is None or not total_value.is_integer() or total_value <= 0:
        raise ValueError("invalid Tencent A-share rank total")
    total = int(total_value)
    ranked = data.get("rank_list")
    expected = min(count, max(0, total - offset))
    if not isinstance(ranked, list) or len(ranked) != expected:
        raise ValueError("incomplete Tencent A-share rank slice")
    rows = []
    for item in ranked:
        if not isinstance(item, dict):
            raise ValueError("invalid Tencent A-share rank row")
        symbol = str(item.get("code") or "")[2:]
        change = _sd()._parse_float(item.get("zdf"))
        if not symbol or change is None or not math.isfinite(change):
            raise ValueError("invalid Tencent A-share rank row")
        rows.append({"symbol": symbol, "name": item.get("name"), "change_pct": change})
    return total, rows


def _movers_a(desc: bool) -> tuple[int, list[dict], str]:
    try:
        total, movers = _movers("A", desc)
        return total, movers, "eastmoney"
    except Exception:
        total, movers = _tencent_a_rank(0, 5, desc=desc)
        return total, movers if desc else movers[::-1], "tencent"


def _median_change_a(em_total: int, tx_total: int, up: int, flat: int, counted: int) -> tuple[float, str] | None:
    if counted <= 0:
        return None
    k = (counted + 1) // 2
    if up < k <= up + flat:
        return 0.0, "eastmoney"
    if em_total > 0:
        try:
            value = _clist_change_at("A", k if k <= up else k + em_total - counted)
            if value is not None:
                return value, "eastmoney"
        except Exception:
            pass
    if tx_total <= 0:
        tx_total, _ = _tencent_a_rank(0, 1, desc=True)
    offset = (tx_total - 1) // 2
    resp_total, rows = _tencent_a_rank(offset, 1, desc=True)
    if not rows or (resp_total - 1) // 2 != offset:
        return None
    return rows[0]["change_pct"], "tencent"


def _market_stats_a() -> dict:
    """A-share breadth from eastmoney's 涨跌分布 (buckets ±11 are limit moves) — no per-stock rows."""
    from concurrent.futures import ThreadPoolExecutor

    warnings = []

    def optional(future, field, default):
        try:
            value = future.result() if future is not None else None
            if value is not None:
                return value
        except Exception:
            pass
        warnings.append(f"{field} unavailable")
        return default

    with ThreadPoolExecutor(max_workers=4) as pool:
        fenbu_f = pool.submit(_sd()._get_json, "https://push2ex.eastmoney.com/getTopicZDFenBu", _EM_LIMIT_POOL)
        turnover_f = pool.submit(_a_total_turnover)
        gainers_f = pool.submit(_movers_a, True)
        losers_f = pool.submit(_movers_a, False)
        body = _sd()._eastmoney_data(fenbu_f.result(), "breadth distribution") or {}
        buckets = {int(k): int(v) for item in body.get("fenbu") or [] for k, v in item.items()}
        if not buckets:
            raise ValueError("eastmoney breadth distribution unavailable")
        total_turnover, turnover_src, turnover_dates = optional(turnover_f, "total_turnover", (None, "", None))
        gainers_total, gainers, gainers_src = optional(gainers_f, "top5_gainers", (0, [], ""))
        losers_total, losers, losers_src = optional(losers_f, "top5_losers", (0, [], ""))
        em_total = (gainers_total if gainers_src == "eastmoney" else 0) or (
            losers_total if losers_src == "eastmoney" else 0
        )
        tx_total = (gainers_total if gainers_src == "tencent" else 0) or (
            losers_total if losers_src == "tencent" else 0
        )

    up = sum(v for k, v in buckets.items() if k > 0)
    down = sum(v for k, v in buckets.items() if k < 0)
    flat = buckets.get(0, 0)
    trade_date = _breadth_trade_date(body.get("qdate"))
    if turnover_src == "tencent":
        if not trade_date or not turnover_dates or any(d is None for d in turnover_dates):
            total_turnover, turnover_src = None, ""
            warnings.append("total_turnover unavailable: Tencent index trade date unknown")
        elif any(d != trade_date for d in turnover_dates):
            seen = ", ".join(sorted(set(turnover_dates)))
            total_turnover, turnover_src = None, ""
            warnings.append(
                f"total_turnover unavailable: Tencent index trade dates ({seen}) do not match breadth trade_date {trade_date}"
            )

    with ThreadPoolExecutor(max_workers=3) as pool:
        median_f = pool.submit(_median_change_a, em_total, tx_total, up, flat, up + down + flat)
        zt_samples, dt_samples = [], []
        if trade_date:
            pool_date = trade_date.replace("-", "")
            zt_f = pool.submit(_limit_samples, "getTopicZTPool", "fbt:asc", pool_date)
            dt_f = pool.submit(_limit_samples, "getTopicDTPool", "fund:asc", pool_date)
            zt_samples = optional(zt_f, "limit_up_samples", [])
            dt_samples = optional(dt_f, "limit_down_samples", [])
        else:
            warnings.append("limit_up_samples and limit_down_samples unavailable: unknown trade date")
        median_change, median_src = optional(median_f, "median_change_pct", (None, ""))

    used_tencent = "tencent" in (turnover_src, gainers_src, losers_src, median_src)
    return {
        "total_stocks": up + down + flat,
        "up_count": up,
        "down_count": down,
        "flat_count": flat,
        "limit_up_count": buckets.get(11, 0),
        "limit_down_count": buckets.get(-11, 0),
        "median_change_pct": median_change,
        "total_turnover": total_turnover,
        "top5_gainers": gainers,
        "top5_losers": losers,
        "limit_up_samples": zt_samples,
        "limit_down_samples": dt_samples,
        "source": "eastmoney+tencent" if used_tencent else "eastmoney",
        "trade_date": trade_date,
        **({"warnings": warnings} if warnings else {}),
    }


def _market_stats_a_legu() -> dict:
    """Legu (乐咕) A-share breadth as the eastmoney fallback (issue #115).

    Provides up/down/flat and limit-up/down counts only; median, turnover and
    per-stock mover/limit samples are eastmoney-only and stay null here."""
    import akshare as ak

    df = _sd()._akshare_retry(ak.stock_market_activity_legu)
    if df is None or df.empty:
        raise ValueError("legu market activity returned empty")
    activity = {str(r["item"]).strip(): r["value"] for _, r in df.iterrows()}

    def count(key):
        v = _sd()._parse_float(activity.get(key))
        return int(v) if v is not None else 0

    up, down, flat = count("上涨"), count("下跌"), count("平盘")
    if up + down + flat <= 0:
        raise ValueError("legu market activity has no breadth counts")
    return {
        "total_stocks": up + down + flat,
        "up_count": up,
        "down_count": down,
        "flat_count": flat,
        "limit_up_count": count("涨停"),
        "limit_down_count": count("跌停"),
        "median_change_pct": None,
        "total_turnover": None,
        "top5_gainers": [],
        "top5_losers": [],
        "limit_up_samples": [],
        "limit_down_samples": [],
        "source": "legu",
        "trade_date": _breadth_trade_date(activity.get("统计日期")),
        "warnings": [
            "LeGu breadth does not provide: median_change_pct, total_turnover, top5_gainers, top5_losers, "
            "limit_up_samples, limit_down_samples"
        ],
    }


def _market_stats_clist(market: str) -> dict:
    """HK/US breadth: the up/down boundaries of the change-ranked list, found by binary search."""
    from concurrent.futures import ThreadPoolExecutor

    total, gainers = _movers(market, True)
    if not total:
        raise ValueError(f"eastmoney {market} list unavailable")
    # The two binary searches (~15 sequential requests each) and the loser list are independent.
    with ThreadPoolExecutor(max_workers=3) as pool:
        losers_f = pool.submit(_movers, market, False)
        up_f, down_f = (pool.submit(_leading_count, market, total, rising) for rising in (True, False))
        _, losers = losers_f.result()
        up, down = up_f.result(), down_f.result()
    flat = total - up - down
    return {
        "total_stocks": total,
        "up_count": up,
        "down_count": down,
        "flat_count": flat,
        "median_change_pct": _median_change(market, total, up, flat, total),
        "top5_gainers": gainers,
        "top5_losers": losers,
        # No daily price limits; a turnover total would need every row.
        **dict.fromkeys(("limit_up_count", "limit_down_count", "limit_up_samples", "limit_down_samples")),
        "total_turnover": None,
        "market": market,
        "source": "eastmoney_rank",
        "turnover_currency": "HKD" if market == "HK" else "USD",
    }


def _market_stats_tradingview_hk() -> dict:
    """Fetch quoted HK breadth and movers with bounded, server-ranked requests."""
    from concurrent.futures import ThreadPoolExecutor

    def ranked(operation, size, offset=0, order="desc"):
        payload = _sd()._tradingview_scan(
            "hongkong",
            {
                "columns": ["name", "description", "change"],
                "filter": [*_sd()._TV_HK_STOCK_FILTERS, {"left": "change", "operation": operation, "right": 0}],
                "sort": {"sortBy": "change", "sortOrder": order},
                "range": [offset, offset + size],
            },
        )
        count, data = payload.get("totalCount"), payload.get("data")
        if (
            type(count) is not int
            or count < 0
            or not isinstance(data, list)
            or len(data) != min(size, max(0, count - offset))
        ):
            raise ValueError("invalid TradingView HK market breadth response")
        rows = []
        for item in data:
            code, name, change = item["d"]
            if not isinstance(change, (int, float)) or not math.isfinite(change):
                raise ValueError("invalid TradingView HK market breadth row")
            rows.append({"symbol": _clist_symbol("HK", code), "name": name, "change_pct": round(change, 4)})
        return count, rows

    with ThreadPoolExecutor(max_workers=3) as pool:
        up_f = pool.submit(ranked, "greater", 5)
        down_f = pool.submit(ranked, "less", 5, order="asc")
        flat_f = pool.submit(ranked, "equal", 1)
        up, gainers = up_f.result()
        down, losers = down_f.result()
        flat, _ = flat_f.result()
    total = up + down + flat  # Only quotes with a reported percent change count.
    if not total:
        raise ValueError("TradingView HK market breadth unavailable")
    mid = (total + 1) // 2
    median = 0.0
    if mid <= up:
        _, rows = ranked("greater", 1, mid - 1)
        median = rows[0]["change_pct"] if rows else None
    elif mid > up + flat:
        _, rows = ranked("less", 1, total - mid, order="asc")
        median = rows[0]["change_pct"] if rows else None
    return {
        "total_stocks": total,
        "up_count": up,
        "down_count": down,
        "flat_count": flat,
        "median_change_pct": median,
        "top5_gainers": gainers,
        "top5_losers": losers[::-1],
        **dict.fromkeys(
            ("limit_up_count", "limit_down_count", "limit_up_samples", "limit_down_samples", "total_turnover")
        ),
        "market": "HK",
        "source": "tradingview_rank",
        "turnover_currency": "HKD",
    }


def cmd_market_stats(args):
    market = getattr(args, "market", "A")
    try:
        with socket_timeout(25):
            if market == "HK":
                stats = _sd()._failover(
                    [
                        ("eastmoney", lambda: _sd()._market_stats_clist("HK")),
                        ("tradingview", _sd()._market_stats_tradingview_hk),
                    ],
                    label="market_stats_hk",
                )
            elif market == "A":
                stats = _sd()._failover(
                    [("eastmoney", _sd()._market_stats_a), ("legu", _sd()._market_stats_a_legu)],
                    label="market_stats_a",
                )
            else:
                stats = _sd()._market_stats_clist(market)
        if isinstance(stats, dict) and stats.get("source") in {"legu", "tradingview_rank"}:
            stats.setdefault("fallback_used", True)
            stats.setdefault("fallback_reason", f"eastmoney market_stats unavailable; used {stats['source']}")
        # The mean needs every stock's change; the key stays for the JSON contract.
        return _sd()._clean_row({"avg_change_pct": None, **stats})
    except Exception as e:
        return {"error": error_message(e)}
