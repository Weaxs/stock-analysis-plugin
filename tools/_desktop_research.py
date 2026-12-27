"""On-demand desktop research. All amounts use unscaled reporting currency."""

from datetime import date, timedelta

from _research_valuation_quality import compute_extended_quality_metrics


def ratio(a, b, scale=1):
    return a / b * scale if a is not None and b is not None and b > 0 else None


def difference(a, b):
    return a - b if a is not None and b is not None else None


def quality(periods):
    result = []
    previous = {}
    for row in sorted(periods, key=lambda r: r["period_end"]):
        day = date.fromisoformat(row["period_end"])
        if previous and (
            not 350 <= (day - date.fromisoformat(previous["period_end"])).days <= 380
            or previous.get("currency") != row.get("currency")
            or previous.get("revenue_basis") != row.get("revenue_basis")
        ):
            previous = {}

        def metrics(r):
            return {
                k: dict(value=v, unit=r["currency"], basis="annual")
                for k, v in r.items()
                if isinstance(v, (int, float))
            }

        def avg(key, previous=previous, row=row):
            a, b = previous.get(key), row.get(key)
            return (a + b) / 2 if a is not None and b is not None else None

        def growth(key, previous=previous, row=row):
            return difference(ratio(row.get(key), previous.get(key), 100), 100)

        def capital(r):
            net = difference(r.get("total_debt"), r.get("cash"))
            return r["equity"] + net if net is not None and r.get("equity") is not None else None

        g = row.get
        sales, income, op = g("revenue"), g("net_income"), g("operating_income")
        assets, equity = avg("total_assets"), avg("equity")
        tax = ratio(g("income_tax"), g("pretax_income"))
        days = (day - date.fromisoformat(previous["period_end"])).days if previous else 365
        ar = ratio(avg("accounts_receivable"), sales, days)
        inv = ratio(avg("inventory"), g("cost"), days)
        ap = ratio(avg("payables"), g("cost"), days)
        cap = capital(row)
        prev = capital(previous)
        roic = ratio(op * (1 - tax), (cap + prev) / 2, 100) if None not in (op, tax, cap, prev) else None
        result.append(
            dict(
                row,
                **compute_extended_quality_metrics(metrics(previous), metrics(row)),
                fcf=difference(g("operating_cash_flow"), g("capital_expenditure")),
                roe=ratio(income, equity, 100),
                net_margin=ratio(income, sales, 100),
                gross_margin=ratio(g("gross_profit"), sales, 100),
                operating_margin=ratio(op, sales, 100),
                asset_turnover=ratio(sales, assets),
                leverage=ratio(assets, equity),
                adjusted_growth=growth("adjusted_income"),
                nonrecurring_share=ratio(difference(g("parent_income"), g("adjusted_income")), g("parent_income"), 100),
                sales_growth=growth("revenue"),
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
        previous = row
    return result


def china_income(symbol, periods):
    import akshare as ak
    from stock_data import _cached_frame, _parse_float, _sanitize

    frame = _cached_frame("desktop-income:" + symbol, lambda: ak.stock_financial_abstract(symbol=symbol))
    frame = frame.drop_duplicates("指标").set_index("指标")
    for r in periods:
        end = r["period_end"].replace("-", "")
        if end not in frame or r["currency"] != "CNY":
            continue
        for name, key in [
            ("归母净利润", "parent_income"),
            ("扣非净利润", "adjusted_income"),
            ("稀释每股收益", "reported_diluted_eps"),
        ]:
            r[key] = _sanitize(_parse_float(frame[end].get(name)))


def statements(symbol):
    from stock_data import DAY, _yf_dcf_inputs, cached

    raw = cached("desktop-annual-v1:" + symbol, DAY, lambda: _yf_dcf_inputs(symbol, 5))
    periods = [
        r
        for r in raw["periods"]
        if r.get("currency") and any(r.get(k) is not None for k in ("revenue", "net_income", "operating_cash_flow"))
    ]
    if not periods:
        return {"error": "缺少可核实币种的年度报表"}
    for row in periods:
        if row.get("debt_incomplete"):
            row["total_debt"] = None
    warning = None
    if symbol.isdigit() and len(symbol) == 6:
        try:
            china_income(symbol, periods)
        except Exception:
            warning = "A 股归母、扣非数据暂不可用"
    rows = quality(periods)
    snap = raw["snapshot"]
    last = rows[-1]
    if snap.get("currency") == last["currency"]:
        last["fcf_yield"] = ratio(last["fcf"], snap.get("marketCap"), 100)
    return dict(symbol=symbol, warning=warning, periods=rows, source=raw["source"], sector=raw["sector"], snapshot=snap)


def desktop(p):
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


def history(symbol, adjusted=False):
    import yfinance as yf
    from stock_data import _yf_financial_symbol

    table = yf.Ticker(_yf_financial_symbol(symbol)).history(period="2y", auto_adjust=adjusted)
    return {str(day.date()): float(x) for day, x in table["Close"].dropna().items() if x > 0}


def bridge(series):
    from stateless_analysis import positive, price_bridge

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

    from value_data import valuation_history

    prices = history(symbol)
    raw = valuation_history(SimpleNamespace(symbol=symbol, years=1))
    series = [
        dict(date=r["date"], close=prices[r["date"]], pe=r["pe_ttm"], eps=prices[r["date"]] / r["pe_ttm"])
        for r in raw["history"]
        if r["date"] in prices and r.get("pe_ttm") and r["pe_ttm"] > 0
    ]
    if len(series) < 2:
        return {"error": "股价和正市盈率没有足够共同日期"}
    return dict(series=series, source=raw["source"], **bridge(series))


def expectations(symbol, cutoff=None):
    from _consensus import consensus
    from stock_data import _tushare, _yf_financial_symbol, detect_market

    if cutoff and date.fromisoformat(cutoff) > date.today():
        raise ValueError("future cutoff")
    raw = consensus(symbol, detect_market(symbol), _yf_financial_symbol, cutoff, _tushare)
    estimates = [r for r in raw["estimates"] if r["metric"] == "eps"]
    out = dict(estimates=estimates, attribution=raw.get("attribution"), changes=[])
    if cutoff:
        return out
    from stateless_analysis import revisions

    try:
        prices = history(symbol)
    except Exception:
        return out
    for r in estimates:
        if not r.get("trend") or not r.get("currency") or not prices or not r.get("basis"):
            continue
        for n in [7, 30, 60, 90]:
            eps = r["trend"].get(f"{n}daysAgo")
            if eps is None:
                continue
            target = date.fromisoformat(raw["fetched_at"][:10]) - timedelta(days=n)
            day = max(
                (d for d in prices if target - timedelta(days=7) <= date.fromisoformat(d) <= target), default=None
            )
            end = max(prices)
            if day and day < end:
                delta = revisions(
                    dict(
                        period=r["period"],
                        currency=r["currency"],
                        previous=dict(date=day, price=prices[day], eps=eps),
                        current=dict(date=end, price=prices[end], eps=r["mean"]),
                    )
                )
                out["changes"].append(dict(days=n, old=eps, new=r["mean"], **delta))
    return out


def events(p):
    from _stock_codes import detect_market
    from stateless_analysis import event_study, revisions

    symbol = p["symbol"]
    index = {"A": "sh000300", "HK": "^HSI", "US": "^GSPC"}[detect_market(symbol)]
    details = []
    for row in p.get("events", []) if p["view"] == "events" else []:
        day = row["date"]
        event = dict(date=row.get("session") or day)
        if date.fromisoformat(event["date"]) < date.fromisoformat(day):
            raise ValueError("invalid session")
        if "estimate" in row:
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
            event.update(
                surprise_pct=surprise["surprise_pct"],
                surprise_bucket={"above": "beat", "below": "miss", "inline": "inline"}[surprise["direction"]],
            )
        details.append(event)

    def bars(ticker):
        return [dict(date=k, close=v) for k, v in history(ticker, True).items()]

    stock = p["stock"] if "stock" in p else bars(symbol)
    if "benchmark" in p:
        benchmark = p["benchmark"]
        source = "explicit"
    elif index == "sh000300":
        from types import SimpleNamespace

        from stock_data import cmd_kline

        benchmark = cmd_kline(SimpleNamespace(symbol=index, period="daily", count=510))
        if not isinstance(benchmark, list) or len(benchmark) < 2:
            raise ValueError("missing benchmark")
        source = benchmark[-1].get("source", "沪深300")
    else:
        benchmark = bars(index)
        source = "Yahoo"
    retrospective = p["view"] == "earnings"
    if retrospective:
        details = earnings_details(symbol, p.get("reports"), {r["date"] for r in stock})
    stock_dates = {r["date"] for r in stock}
    if any(entry.get("session") and entry["session"] not in stock_dates for entry in p.get("events") or []):
        raise ValueError("explicit trading session missing")
    if any(row["date"] < min(stock_dates) for row in details):
        raise ValueError("outside history")
    return dict(
        retrospective=retrospective,
        benchmark=index,
        **event_study(
            dict(
                prices=stock,
                benchmark_prices=benchmark,
                price_basis=f"Yahoo 复权收盘价 · {source} 指数点位" if "stock" not in p else "explicit",
                event_details=details,
                horizons=[-20, -5, 0, 1, 5, 20],
            )
        ),
    )


def earnings_details(symbol, reports, dates):
    """Provider's retrospective series has no dated consensus archive."""
    from stock_data import _yf_financial_symbol, detect_market
    from value_data import _with_sessions

    if reports is None:
        import yfinance as yf

        frame = yf.Ticker(_yf_financial_symbol(symbol)).earnings_dates
        reports = [
            dict(timestamp=t.isoformat(), estimate=float(row["EPS Estimate"]), actual=float(row["Reported EPS"]))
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
        result[day] = dict(
            date=day,
            label=f"{r['timestamp']} · EPS {estimate:g} → {actual:g}",
            surprise_pct=ratio(delta, abs(estimate), 100),
            surprise_bucket="beat" if delta > 0 else "miss" if delta < 0 else "inline",
        )
    return list(result.values())
