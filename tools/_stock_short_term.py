"""A-share short-term sentiment, margin trading, and northbound flow extracted from stock_data."""

import re
from datetime import datetime, timedelta

import _stock_providers as providers
from _stock_codes import _cn_code, is_a_share_listing
from _subproc import error_message, socket_timeout


def _resolve_cn_data_date(raw: str) -> tuple[datetime, datetime]:
    """Resolve a requested date (YYYYMMDD) to the CN trading day its data belongs to.

    eastmoney's zt-pool/LHB endpoints silently clamp any date later than the latest
    trading day to that day and answer EMPTY for past non-trading days, so the
    requested date never proves the data's date (issue #31). Returns
    (requested, data_date) as datetimes — data_date is the last trading day at or
    before min(requested, today): weekends, holidays and future dates all resolve
    backward. Raises ValueError on malformed input."""
    from trading_calendar import cn_trade_dates  # flat sibling import

    req = datetime.strptime(raw, "%Y%m%d")
    d = min(req, providers._cn_now().replace(hour=0, minute=0, second=0, microsecond=0))
    trade_dates = cn_trade_dates(d.year)
    if d.month == 1:  # the walk-back can cross into December of the previous year
        trade_dates |= cn_trade_dates(d.year - 1)
    for _ in range(20):  # 春节/国庆 plus adjoining weekends fit well within 20 days
        # empty trade-date set (calendar fetch failed) → weekday-only approximation
        if d.weekday() < 5 and (not trade_dates or d.strftime("%Y-%m-%d") in trade_dates):
            break
        d -= timedelta(days=1)
    return req, d


def cmd_limit_up_pool(args):
    """A-share limit-up pool (涨停池) for one trading day via eastmoney.

    The requested date is first resolved to the trading day the data belongs to
    (_resolve_cn_data_date); when they differ the payload carries requested_date
    and stale=True so a weekend/future request can't be misread as that day's pool.
    Known limitation: on a trading day before that day's pool is published, the
    request resolves to itself and no stale label is emitted (the zt-pool payload
    carries no date column to cross-check against)."""
    try:
        req, data_day = _resolve_cn_data_date((args.date or providers._cn_now().strftime("%Y%m%d")).replace("-", ""))
    except ValueError:
        return {"error": f"limit_up_pool: invalid --date {args.date!r} (want YYYYMMDD)"}
    date = data_day.strftime("%Y%m%d")
    requested = req.strftime("%Y%m%d")
    result = {"date": date}
    if req != data_day:
        result["requested_date"] = requested
        result["stale"] = True
        result["note"] = f"{requested} is not a trading day or has no data yet; showing the last trading day {date}"
    try:
        import akshare as ak

        df = providers._akshare_retry(ak.stock_zt_pool_em, date=date)
        if df is None or df.empty:
            result["count"] = 0
            result["max_consecutive_boards"] = 0
            result["pool"] = []
            if date != requested:
                result["note"] = (
                    f"{requested} is not a trading day or has no data yet; "
                    f"last trading day {date} has no limit-up pool data"
                )
            else:
                result["note"] = f"no limit-up pool data for {date}"
            return result
        col_map = {
            "代码": "code",
            "名称": "name",
            "涨跌幅": "change_pct",
            "最新价": "price",
            "成交额": "turnover",
            "流通市值": "float_market_cap",
            "总市值": "total_market_cap",
            "换手率": "turnover_rate",
            "封板资金": "seal_amount",
            "首次封板时间": "first_seal_time",
            "最后封板时间": "last_seal_time",
            "炸板次数": "break_count",
            "涨停统计": "limit_up_stat",
            "连板数": "consecutive_boards",
            "所属行业": "industry",
        }
        df = df.rename(columns=col_map)
        keep = [c for c in col_map.values() if c in df.columns]
        pool = [providers._clean_row(r) for r in df[keep].to_dict("records")]
        boards = [r["consecutive_boards"] for r in pool if isinstance(r.get("consecutive_boards"), (int, float))]
        result["count"] = len(pool)
        result["max_consecutive_boards"] = max(boards) if boards else 0
        result["pool"] = pool
        return result
    except Exception as e:
        return {"error": f"limit_up_pool date={requested}: {error_message(e)}"}


def _dragon_tiger_em(raw: str) -> list:
    """Eastmoney 龙虎榜 via akshare stock_lhb_detail_em."""
    import akshare as ak
    import pandas as pd

    df = providers._akshare_retry(ak.stock_lhb_detail_em, start_date=raw, end_date=raw)
    if df is None or df.empty:
        return []
    col_map = {
        "代码": "code",
        "名称": "name",
        "上榜日": "list_date",
        "收盘价": "close",
        "涨跌幅": "change_pct",
        "龙虎榜净买额": "net_buy",
        "龙虎榜买入额": "buy_amount",
        "龙虎榜卖出额": "sell_amount",
        "龙虎榜成交额": "lhb_turnover",
        "上榜原因": "reason",
        "解读": "interpretation",
    }
    df = df.rename(columns=col_map)
    keep = [c for c in col_map.values() if c in df.columns]
    df = df[keep]
    if "net_buy" in df.columns:
        df["net_buy"] = pd.to_numeric(df["net_buy"], errors="coerce")
    return [providers._clean_row(r) for r in df.to_dict("records")]


def _dragon_tiger_sina(raw: str) -> list:
    """Sina 龙虎榜每日详情 via akshare stock_lhb_detail_daily_sina.

    Sina has no 涨跌幅/净买额/买入额/卖出额/上榜日/解读 — its 指标 column is the
    listing reason and list_date is filled from the query date. A stock listed for
    several reasons appears once per reason (sina's page layout)."""
    import akshare as ak

    df = providers._akshare_retry(ak.stock_lhb_detail_daily_sina, date=raw)
    if df is None or df.empty:
        return []
    col_map = {
        "股票代码": "code",
        "股票名称": "name",
        "收盘价": "close",
        "指标": "reason",
    }
    df = df.rename(columns=col_map)
    keep = [c for c in col_map.values() if c in df.columns]
    rows = [providers._clean_row(r) for r in df[keep].to_dict("records")]
    date_iso = f"{raw[:4]}-{raw[4:6]}-{raw[6:8]}"
    for r in rows:
        r["list_date"] = date_iso
    return rows


def cmd_dragon_tiger(args):
    """A-share dragon-tiger list (龙虎榜) for one trading day: eastmoney → sina.

    Same date resolution as cmd_limit_up_pool (issue #31): a non-trading or future
    date is served the last trading day's list, labeled with requested_date and
    stale=True."""
    if args.symbol is not None and not is_a_share_listing(args.symbol):
        return {"error": "dragon_tiger requires an A-share stock code when filtering by symbol"}
    try:
        req, data_day = _resolve_cn_data_date((args.date or providers._cn_now().strftime("%Y-%m-%d")).replace("-", ""))
    except ValueError:
        return {"error": f"dragon_tiger: invalid --date {args.date!r} (want YYYY-MM-DD)"}
    raw = data_day.strftime("%Y%m%d")
    date = data_day.strftime("%Y-%m-%d")
    requested_iso = req.strftime("%Y-%m-%d")
    sources = [
        providers._sourced("eastmoney", lambda: _dragon_tiger_em(raw)),
        providers._sourced("sina", lambda: _dragon_tiger_sina(raw)),
    ]
    try:
        rows = providers._failover(sources, label=f"dragon_tiger:{raw}")
    except Exception as e:
        return {"error": error_message(e)}
    stale = req != data_day
    if not rows:
        result = {"date": date, "count": 0, "items": []}
        if stale:
            result["requested_date"] = requested_iso
            result["stale"] = True
            result["note"] = (
                f"{requested_iso} is not a trading day or has no data yet; "
                f"last trading day {date} has no dragon-tiger data"
            )
        else:
            result["note"] = f"no dragon-tiger data for {date}"
        return result
    source = rows[0]["source"]
    if args.symbol is not None:
        want = _cn_code(args.symbol)[2:]
        rows = [r for r in rows if str(r.get("code")) == want]
    if any(isinstance(r.get("net_buy"), (int, float)) for r in rows):
        rows = sorted(
            rows,
            key=lambda r: abs(r["net_buy"]) if isinstance(r.get("net_buy"), (int, float)) else 0,
            reverse=True,
        )
    items = [{k: v for k, v in r.items() if k != "source"} for r in rows[: args.top]]
    result = {"date": date, "count": len(items), "items": items, "source": source}
    if stale:
        result["requested_date"] = requested_iso
        result["stale"] = True
        result["note"] = f"{requested_iso} is not a trading day or has no data yet; showing the last trading day {date}"
    return result


def _strip_exchange_prefix(row: dict) -> dict:
    """Bare the exchange prefix on row["code"] ("SZ000001" → "000001", original kept in
    code_full). Bare 6-digit codes pass through unchanged."""
    m = re.fullmatch(r"(sh|sz|bj)(\d{6})", str(row.get("code") or ""), re.IGNORECASE)
    if m:
        row["code_full"] = row["code"]
        row["code"] = m.group(2)
    return row


def _hot_stocks_em() -> list:
    """Eastmoney 人气榜 via akshare stock_hot_rank_em."""
    import akshare as ak

    df = providers._akshare_retry(ak.stock_hot_rank_em)
    if df is None or df.empty:
        return []
    col_map = {
        "当前排名": "rank",
        "代码": "code",
        "股票名称": "name",
        "最新价": "price",
        "涨跌幅": "change_pct",
    }
    df = df.rename(columns=col_map)
    keep = [c for c in col_map.values() if c in df.columns]
    return [_strip_exchange_prefix(providers._clean_row(r)) for r in df[keep].to_dict("records")]


def _hot_stocks_baidu() -> list:
    """Baidu 股市通热搜 via akshare stock_hot_search_baidu. No code/price columns —
    only the stock name — and 涨跌幅 strings carry a % suffix."""
    import akshare as ak

    df = providers._akshare_retry(
        ak.stock_hot_search_baidu,
        symbol="A股",
        date=providers._cn_now().strftime("%Y%m%d"),
        time="今日",
    )
    if df is None or df.empty:
        return []
    rows = []
    for i, r in enumerate(df.to_dict("records"), 1):
        pct = str(r.get("涨跌幅") or "").replace("%", "")
        rows.append(
            providers._clean_row({"rank": i, "name": r.get("名称/代码"), "change_pct": providers._parse_float(pct)})
        )
    return rows


def cmd_hot_stocks(args):
    """A-share popularity ranking (人气榜): eastmoney → baidu.

    The xueqiu leg was dropped: akshare's stock_hot_follow_xq accepts no user token
    and its built-in xq_a_token is stale (xueqiu answers 400016), so the leg could
    never win — failover errors now name only the sources that actually ran."""
    sources = [
        providers._sourced("eastmoney", _hot_stocks_em),
        providers._sourced("baidu", _hot_stocks_baidu),
    ]
    try:
        rows = providers._failover(sources, label="hot_stocks")
    except Exception as e:
        return {"error": error_message(e)}
    if not rows:
        return {"count": 0, "items": [], "note": "no hot-rank data available"}
    items = [{k: v for k, v in r.items() if k != "source"} for r in rows[: args.top]]
    return {"count": len(items), "items": items, "source": rows[0]["source"]}


# --------------- margin_trading / northbound_flow (A-share only) ---------------

# Eastmoney per-stock margin detail (RPTA_WEB_RZRQ_GGMX) → output keys
_MARGIN_COLUMNS = {
    "SCODE": "symbol",
    "SECNAME": "name",
    "RZYE": "margin_balance",
    "RZMRE": "margin_buy",
    "RZCHE": "margin_repay",
    "RQYL": "short_balance_shares",
    "RQMCL": "short_sell_shares",
    "RQCHL": "short_repay_shares",
    "RQYE": "short_balance",
    "RZRQYE": "total_balance",
}


def cmd_margin_trading(args):
    """Per-stock margin trading detail (融资融券) for the last N trading days, newest first.

    One server-filtered eastmoney query returns exactly this stock's rows (两融明细 T 日晚间才发布 —
    a morning run ends at the previous day)."""
    if not is_a_share_listing(args.symbol):
        return {"error": "margin_trading only available for A-shares"}
    days = getattr(args, "days", 10)
    if days < 1:
        return {"error": f"days must be a positive integer, got {days}"}
    days = min(days, 60)
    bare = _cn_code(args.symbol)[2:]
    try:
        with socket_timeout(25):
            _, records = providers._em_datacenter("RPTA_WEB_RZRQ_GGMX", f'(SCODE="{bare}")', "DATE", days)
        rows = [
            providers._clean_row(
                {"date": str(r.get("DATE", ""))[:10]} | {key: r.get(col) for col, key in _MARGIN_COLUMNS.items()}
            )
            for r in records
        ]
        if not rows:
            return {"symbol": args.symbol, "error": f"no margin trading data for {args.symbol} (可能不是两融标的)"}
        if getattr(args, "include_ratio", False):
            try:
                with socket_timeout(25):
                    history = (
                        providers._failover(
                            [
                                ("akshare", lambda: providers._kline_akshare(bare, "daily", days + 10)),
                                ("efinance", lambda: providers._kline_efinance(bare, "daily", days + 10)),
                                ("baostock", lambda: providers._kline_baostock(bare, "daily", days + 10)),
                            ],
                            label=f"margin_turnover:{bare}",
                        )
                        or []
                    )
                    turnovers = {
                        str(r.get("date"))[:10]: providers._sanitize(providers._parse_float(r.get("turnover")))
                        for r in history
                    }
            except Exception:
                turnovers = {}
            for row in rows:
                turnover = turnovers.get(row["date"])
                buy = providers._sanitize(providers._parse_float(row.get("margin_buy")))
                row["turnover"] = turnover
                row["margin_buy_ratio_pct"] = (
                    round(buy / turnover * 100, 4) if buy is not None and turnover and turnover > 0 else None
                )
                if row["margin_buy_ratio_pct"] is None:
                    row["margin_buy_ratio_note"] = "matching-date CNY turnover unavailable"
        return rows
    except Exception as e:
        return {"error": error_message(e)}


def _northbound_row_is_shell(row: dict) -> bool:
    """停披期空壳行：date 之外每个数据字段都是 None。持股市值在停披后被回填 0.0
    （北向持仓市值约 1.9 万亿，0 是缺失哨兵而非真实值），视同 None。"""
    for k, v in row.items():
        if k == "date" or v is None:
            continue
        if k == "hold_market_cap" and not v:
            continue
        return False
    return True


def cmd_northbound_flow(args):
    """Market-level northbound (北向资金) flow history via eastmoney hsgt history.

    Data caliber: the exchanges stopped publishing daily northbound net-buy after
    2024-08-16 — later rows are shells (date only, flow fields all None,
    持股市值 backfilled 0.0) except quarter-end rows, which still disclose
    持股市值. Shell rows are filtered out of the tail(days) window; when nothing
    real remains, a clean error explains the disclosure stop (increase days to
    reach pre-2024-08 history). The series comes back ascending — returned
    newest-first."""
    days = getattr(args, "days", 10)
    if days < 1:
        return {"error": f"days must be a positive integer, got {days}"}
    try:
        import akshare as ak

        with socket_timeout(25):
            df = providers._akshare_retry(ak.stock_hsgt_hist_em, symbol="北向资金")
        if df is None or df.empty:
            return {"error": "northbound flow data unavailable"}
        col_map = {
            "日期": "date",
            "当日成交净买额": "net_buy",
            "买入成交额": "buy_turnover",
            "卖出成交额": "sell_turnover",
            "历史累计净买额": "accum_net_buy",
            "持股市值": "hold_market_cap",
        }
        df = df.rename(columns=col_map)
        keep = [c for c in col_map.values() if c in df.columns]
        rows = [providers._clean_row(r) for r in df[keep].tail(days).to_dict("records")]
        rows = [r for r in rows if not _northbound_row_is_shell(r)]
        if not rows:
            return {
                "error": (
                    "北向资金日度净买额自 2024-08-16 起交易所停止披露，仅此前历史数据可用"
                    f"（当前 days={days} 窗口内无有效数据，加大 days 可取历史）"
                )
            }
        rows.reverse()
        return rows
    except Exception as e:
        return {"error": error_message(e)}
