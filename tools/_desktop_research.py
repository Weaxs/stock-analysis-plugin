"""On-demand desktop research. All amounts use unscaled reporting currency."""

from datetime import date, timedelta

from _research_valuation_quality import INDUSTRY_APPLICABILITY, compute_extended_quality_metrics
from _stock_codes import _US_CLASS_SHARE_RE, detect_market


def ratio(a, b, scale=1):
    return a / b * scale if a is not None and b is not None and b > 0 else None


def difference(a, b):
    return a - b if a is not None and b is not None else None


def _invested_capital(row):
    equity = row.get("consolidated_equity")
    if equity is None and row.get("equity") is not None and row.get("minority_interest") is not None:
        equity = row["equity"] + row["minority_interest"]
    net = difference(row.get("total_debt"), row.get("cash"))
    return equity + net if equity is not None and net is not None else None


def _annual_metrics(row):
    # Operating cash flow and total assets include non-controlling interests.
    values = {
        **row,
        "net_income": row.get("consolidated_income", row.get("net_income")),
        "capex": row.get("capital_expenditure"),
        "depreciation": row.get("depreciation_amortization"),
    }
    return {
        k: dict(value=v, unit=row["currency"], basis="annual") for k, v in values.items() if type(v) in (int, float)
    }


def quality(periods, *, financial=False):
    result = []
    previous = {}
    for row in sorted(periods, key=lambda r: r["period_end"]):
        day = date.fromisoformat(row["period_end"])
        if previous and (
            not 350 <= (day - date.fromisoformat(previous["period_end"])).days <= 380
            or previous.get("currency") != row.get("currency")
        ):
            previous = {}

        before = _annual_metrics(previous)
        if previous.get("revenue_basis") != row.get("revenue_basis"):
            before.pop("revenue", None)

        def avg(key, previous=previous, row=row):
            a, b = previous.get(key), row.get(key)
            if a is None or b is None or min(a, b) < 0 or (key in {"equity", "total_assets"} and min(a, b) == 0):
                return None
            return (a + b) / 2

        def growth(key, previous=previous, row=row):
            return difference(ratio(row.get(key), previous.get(key), 100), 100)

        g = row.get
        sales, income, op = g("revenue"), g("net_income"), g("operating_income")
        assets, equity = avg("total_assets"), avg("equity")
        tax = ratio(g("income_tax"), g("pretax_income"))
        if tax is not None and not 0 <= tax <= 1:
            tax = None
        days = (day - date.fromisoformat(previous["period_end"])).days if previous else 365
        ar = ratio(avg("accounts_receivable"), sales, days)
        inv = ratio(avg("inventory"), g("cost"), days)
        ap = ratio(avg("payables"), g("cost"), days)
        cap, prev = _invested_capital(row), _invested_capital(previous)
        roic = None
        if None not in (op, tax, cap, prev) and min(cap, prev) > 0:
            roic = ratio(op * (1 - tax), (cap + prev) / 2, 100)
        # A consolidated total may include interest revenue while cost of sales excludes interest.
        margin, margin_source = g("reported_gross_margin"), "AKShare"
        if margin is None:
            margin, margin_source = ratio(g("gross_profit"), sales, 100), "Yahoo"
        result.append(
            dict(
                row,
                **compute_extended_quality_metrics(before, _annual_metrics(row)),
                fcf=difference(g("operating_cash_flow"), g("capital_expenditure")),
                roe=ratio(income, equity, 100),
                net_margin=ratio(income, sales, 100),
                gross_margin=None if financial else margin,
                gross_margin_basis=margin_source if not financial and margin is not None else None,
                operating_margin=ratio(op, sales, 100),
                asset_turnover=ratio(sales, assets),
                leverage=ratio(assets, equity),
                adjusted_growth=growth("adjusted_income"),
                nonrecurring_share=ratio(difference(g("parent_income"), g("adjusted_income")), g("parent_income"), 100),
                sales_growth=growth("revenue") if "revenue" in before else None,
                profit_growth=growth("net_income"),
                share_growth=growth("shares_outstanding"),
                receivable_days=ar,
                inventory_days=inv,
                payable_days=ap,
                cash_cycle=ar + inv - ap if None not in (ar, inv, ap) else None,
                net_debt=difference(g("total_debt"), g("cash")),
                short_cover=ratio(g("cash"), g("short_debt")),
                interest_cover=ratio(op, g("interest")),
                roic=roic,
                tax_rate=tax,
            )
        )
        if financial:
            for key in (
                *INDUSTRY_APPLICABILITY["financial"]["exempt"],
                "fcf",
                "roic",
                "net_debt",
                "short_cover",
                "interest_cover",
                "receivable_days",
                "inventory_days",
                "payable_days",
                "cash_cycle",
                "capex_to_depreciation",
            ):
                result[-1][key] = None
        previous = row
    return result


def china_income(symbol, periods):
    import akshare as ak
    from _stock_financials import _cached_frame
    from _stock_providers import _parse_float, _sanitize

    frame = _cached_frame("desktop-income:" + symbol, lambda: ak.stock_financial_abstract(symbol=symbol))
    frame = frame.drop_duplicates("指标").set_index("指标")
    for r in periods:
        end = r["period_end"].replace("-", "")
        if end not in frame or r["currency"] != "CNY":
            continue
        total = _sanitize(_parse_float(frame[end].get("营业总收入")))
        if total is not None and total == r.get("revenue"):
            r["revenue_scope"] = "营业总收入"
        for name, key in [
            ("毛利率", "reported_gross_margin"),
            ("归母净利润", "parent_income"),
            ("扣非净利润", "adjusted_income"),
            ("稀释每股收益", "reported_diluted_eps"),
        ]:
            r[key] = _sanitize(_parse_float(frame[end].get(name)))


def statements(symbol):
    from _cache import DAY, cached
    from _stock_financials import _yf_dcf_inputs

    # Cache a single dated snapshot. A partial info read must not poison subsequent attempts.
    raw = cached("desktop-annual-v2:" + symbol, DAY, lambda: _yf_dcf_inputs(symbol, 5, desktop=True))
    periods = [
        r
        for r in raw["periods"]
        if r.get("currency") and any(r.get(k) is not None for k in ("revenue", "net_income", "operating_cash_flow"))
    ]
    if not periods:
        return {"error": "缺少可核实币种的年度报表"}
    warnings = list(raw["warnings"])
    if symbol.isdigit() and len(symbol) == 6:
        try:
            china_income(symbol, periods)
        except Exception:
            warnings.append("A 股财务摘要暂不可用，毛利率仅按可用的 Yahoo 年报数据计算")
    rows = quality(periods, financial=raw["sector"] == "Financial Services")
    snap = raw["snapshot"]
    class_share = bool(_US_CLASS_SHARE_RE.fullmatch(symbol))
    if class_share:
        # Yahoo may divide the class B price by class A book value per share.
        snap = dict(snap, priceToBook=None)
    last = rows[-1]
    if snap.get("currency") == last["currency"]:
        last["fcf_yield"] = ratio(last["fcf"], snap.get("marketCap"), 100)
    return dict(
        symbol=symbol,
        warning=" · ".join(warnings),
        periods=rows,
        source=raw["source"],
        sector=raw["sector"],
        class_share=class_share,
        snapshot=snap,
    )


def desktop(p):
    from _stock_financials import _quiet_yfinance

    with _quiet_yfinance():
        return _analyze(p)


def _analyze(p):
    if p["view"] == "quality":
        return {"periods": quality(p["periods"])} if "periods" in p else statements(p["symbol"])
    if p["view"] == "bridge":
        return bridge(p["series"])
    if p["view"] == "valuation":
        return valuation(p["symbol"])
    if p["view"] == "expectations":
        return expectations(p["symbol"], p.get("cutoff"))
    if p["view"] in {"events", "earnings"}:
        return events(p)
    raise ValueError("unknown view")


def history(symbol, metadata=None):
    import math

    import yfinance as yf
    from _stock_financials import _yf_financial_symbol
    from value_data import completed_closes

    ticker = yf.Ticker(_yf_financial_symbol(symbol))
    # Close excludes dividends, consistent with the price indices used for event windows.
    table = ticker.history(period="2y", auto_adjust=False)
    market = detect_market(symbol)
    market = "CN" if market == "A" else market
    closes = completed_closes(table["Close"], market)
    if metadata is not None:
        metadata["splits"] = [str(d.date()) for d, v in table.get("Stock Splits", {}).items() if v > 0 and v != 1]
        try:
            metadata["currency"] = ticker.history_metadata.get("currency")
        except Exception:
            metadata["currency"] = None
    return {str(day.date()): float(x) for day, x in closes.items() if x > 0 and math.isfinite(x)}


def bridge(series):
    from _research_attribution import price_bridge
    from _research_inputs import positive

    if len(series) < 2 or series[0]["date"] >= series[-1]["date"]:
        raise ValueError("insufficient overlap")
    a, b = series[0], series[-1]
    return price_bridge(
        a["close"] / positive(a["pe"], "pe"),
        b["close"] / positive(b["pe"], "pe"),
        dict(a, price=a["close"]),
        dict(b, price=b["close"]),
        "TTM",
        "quote",
    )


def valuation(symbol):
    from types import SimpleNamespace

    from sec_edgar import MissingSecIdentity
    from value_data import valuation_history

    try:
        raw = valuation_history(SimpleNamespace(symbol=symbol, years=1))
    except MissingSecIdentity:
        return {"error": "美股历史估值需要配置 SEC_USER_AGENT", "reason": "missing_sec_identity"}
    prices = history(symbol)
    # A single class price cannot value an aggregate share count without conversion ratios.
    combined = raw.get("combined_classes", False)
    multiples = {r["date"]: None if combined else r.get("pe_ttm") for r in raw["history"]}
    series = [
        dict(date=d, close=prices[d], pe=multiples[d], eps=ratio(prices[d], multiples[d]))
        for d in sorted(prices.keys() & multiples.keys())
    ]
    if len(series) < 2:
        return {"error": "股价和市盈率没有足够共同日期"}
    first, last = series[0], series[-1]
    out = dict(series=series, source=raw["source"], price_through=max(prices))
    if raw.get("share_basis"):
        out.update(sampling=raw["sampling"], share_basis=raw["share_basis"], combined_classes=combined)
    if first["eps"] is None or last["eps"] is None:
        # Keep the actual observation window, including the transition into a loss.
        out.update(price_return=last["close"] / first["close"] - 1, eps_contribution=None, multiple_contribution=None)
    else:
        out.update(bridge(series))
    return out


def _nearby_close(prices, target):
    return max((d for d in prices if target - timedelta(days=7) <= date.fromisoformat(d) <= target), default=None)


def expectations(symbol, cutoff=None):
    from _research_attribution import revisions
    from _research_inputs import iso_day
    from _stock_financials import _analyst_consensus
    from trading_calendar import market_now
    from value_data import market_date

    market = detect_market(symbol)
    if cutoff is not None:
        today = market_now("CN" if market == "A" else market).date()
        if not isinstance(cutoff, str) or iso_day(cutoff) > today.isoformat():
            raise ValueError("invalid or future cutoff")
    raw = _analyst_consensus(symbol, cutoff, include_trends=True)
    estimates = [r for r in raw.get("estimates", []) if r["metric"] == "eps"]
    warnings = list(raw.get("warnings", []))
    if raw.get("error"):
        warnings.append(raw["error"])
    out = dict(
        estimates=estimates,
        attribution=raw.get("attribution"),
        changes=[],
        warnings=warnings,
        fetched_at=raw.get("fetched_at"),
        requested_as_of=raw.get("requested_as_of"),
    )
    if cutoff or not any(r.get("trend") for r in estimates):
        return out
    info = {}
    try:
        prices = history(symbol, info)
    except Exception:
        prices = {}
    today = date.fromisoformat(market_date(raw["fetched_at"], market))
    end = _nearby_close(prices, today)
    out["quote_currency"] = info.get("currency")
    for r in estimates:
        if not r.get("trend"):
            continue
        for n in (7, 30, 60, 90):
            eps = r["trend"].get(f"{n}daysAgo")
            if eps is None:
                continue
            day = _nearby_close(prices, today - timedelta(days=n))
            change = dict(
                period=r["period"],
                days=n,
                old=eps,
                new=r["mean"],
                currency=r.get("currency"),
                previous_date=day,
                current_date=end,
                eps_delta=r["mean"] - eps,
                eps_change=r["mean"] / eps - 1 if eps > 0 else None,
                price_return=None,
                eps_contribution=None,
                multiple_contribution=None,
                multiple_change=None,
            )
            if not day or not end or day >= end:
                warnings.append("缺少窗口附近的收盘价，仅列预期变化")
            else:
                change["price_return"] = prices[end] / prices[day] - 1
                if not r.get("currency") or r["currency"] != info.get("currency"):
                    warnings.append("股价与 EPS 币种不同或未知，无法拆分贡献")
                elif not r.get("basis") or any(day < split <= today.isoformat() for split in info["splits"]):
                    warnings.append("EPS 口径不明或区间内有拆并股，无法拆分贡献")
                else:
                    change.update(
                        revisions(
                            dict(
                                period=r["period"],
                                currency=r["currency"],
                                previous=dict(date=day, price=prices[day], eps=eps),
                                current=dict(date=end, price=prices[end], eps=r["mean"]),
                            )
                        )
                    )
            out["changes"].append(change)
    out["warnings"] = list(dict.fromkeys(warnings))
    return out


def _manual_events(symbol, rows, dates):
    from _research_attribution import revisions
    from _research_events_risk import resolve_event_index
    from _research_inputs import iso_day

    details = {}
    for index, row in enumerate(rows):
        day = iso_day(row["date"])
        effective = row.get("session")
        if effective:
            if effective < day or effective not in dates:
                raise ValueError("invalid trading session")
        else:
            idx = resolve_event_index(dates, day, None)
            if idx >= len(dates) or day < dates[0]:
                raise ValueError("outside history")
            effective = dates[idx]
        event = dict(date=effective, disclosure=day, input_index=index)
        if "estimate" in row or "actual" in row:
            common = dict(period=row["period"], currency=row["currency"], basis=row["basis"], symbol=symbol)
            surprise = revisions(
                dict(
                    **common,
                    mode="surprise",
                    previous=dict(
                        **common, date=row["as_of"], kind="consensus", eps=row["estimate"], source=row["source"]
                    ),
                    current=dict(
                        **common, date=day, kind="actual", eps=row["actual"], source="reported EPS supplied by user"
                    ),
                )
            )["eps"]
            kind = row.get("period_type")
            if kind is not None and kind not in {"annual", "quarter", "ytd", "ttm"}:
                raise ValueError("invalid period type")
            event.update(
                sample_basis=(kind or day, row["currency"].strip().upper(), row["basis"].strip().casefold()),
                surprise_pct=surprise["surprise_pct"],
                surprise_bucket={"above": "beat", "below": "miss", "inline": "inline"}[surprise["direction"]],
            )
        # An edit or a second announcement on the same trading day replaces the earlier observation.
        details[effective] = event
    return details


def events(p):
    from _research_events import event_study

    symbol = p["symbol"]
    index = {"A": "sh000300", "HK": "^HSI", "US": "^GSPC"}[detect_market(symbol)]

    def bars(ticker):
        return [dict(date=k, close=v) for k, v in history(ticker).items()]

    stock = p["stock"] if "stock" in p else bars(symbol)
    dates = sorted(r["date"] for r in stock)
    retrospective = p["view"] == "earnings"
    if retrospective:
        details = earnings_details(symbol, p.get("reports"), dates)
    else:
        details = _manual_events(symbol, p["events"], dates)
    if not details:
        return {"error": "没有可对齐交易日的事件"}
    if "benchmark" in p:
        benchmark = p["benchmark"]
        source = "explicit"
    elif index == "sh000300":
        from types import SimpleNamespace

        from _stock_klines import cmd_kline

        benchmark = cmd_kline(SimpleNamespace(symbol=index, period="daily", count=510))
        if not isinstance(benchmark, list) or len(benchmark) < 2:
            raise ValueError("missing benchmark")
        source = benchmark[-1].get("source", "沪深300")
    else:
        benchmark = bars(index)
        source = "Yahoo"
    result = event_study(
        dict(
            prices=stock,
            benchmark_prices=benchmark,
            price_basis=f"Yahoo 收盘价（调拆并股，不含分红） · {source} 指数点位" if "stock" not in p else "explicit",
            event_details=list(details.values()),
            horizons=[-20, -5, 0, 1, 5, 20],
        )
    )
    for event in result["events"]:
        detail = details[event["effective_date"]]
        event["event_date"] = detail["disclosure"]
        if not retrospective:
            event["input_index"] = detail["input_index"]
    if len({d["sample_basis"] for d in details.values() if "sample_basis" in d}) > 1:
        result["pead_summary"]["by_surprise_bucket"] = {}
        result["comparison_warning"] = "财期类型、币种或 EPS 口径不一致或未知，仅展示单次预期差。"
    return dict(retrospective=retrospective, benchmark=index, **result)


def earnings_details(symbol, reports, dates):
    """Provider's retrospective series has no dated consensus archive."""
    from _stock_financials import _yf_financial_symbol
    from _stock_providers import _parse_float, _sanitize
    from value_data import _with_sessions, market_date

    if reports is None:
        import yfinance as yf

        frame = yf.Ticker(_yf_financial_symbol(symbol)).earnings_dates
        reports = [
            dict(
                timestamp=t.isoformat(),
                estimate=float(row["EPS Estimate"]),
                actual=float(row["Reported EPS"]),
                surprise_pct=_sanitize(_parse_float(row.get("Surprise(%)"))),
            )
            for t, row in frame.dropna(subset=["EPS Estimate", "Reported EPS"]).iterrows()
        ]
    records = [dict(r, published_at=r["timestamp"]) for r in reports]
    market = detect_market(symbol)
    _with_sessions({"announcements": records}, "CN" if market == "A" else market)
    result = {}
    for r in records:
        day = r.get("session_date")
        if day not in dates:
            continue
        estimate, actual = r["estimate"], r["actual"]
        delta = actual - estimate
        # Yahoo rounds the displayed EPS. Preserve the provider's more precise surprise where consistent.
        surprise = r.get("surprise_pct")
        if surprise is None or (delta and surprise * delta <= 0):
            surprise = ratio(delta, abs(estimate), 100)
        direction = surprise or delta
        result[day] = dict(
            date=day,
            disclosure=market_date(r["timestamp"], market),
            label=f"{r['timestamp']} · EPS {estimate:g} → {actual:g}",
            surprise_pct=surprise,
            surprise_bucket="beat" if direction > 0 else "miss" if direction < 0 else "inline",
        )
    return result
