"""Financial statements, DCF inputs, and analyst consensus orchestration extracted from stock_data."""

import contextlib
import logging
import os
import threading
from datetime import date, datetime, timedelta, timezone

import _stock_providers as providers
from _cache import DAY, cached
from _stock_codes import _canonical_symbol, _cn_code, detect_market, is_index_symbol, require_hk_code
from _subproc import error_message, finite_float, first_finite


def _financials_a_row(r) -> dict:
    return providers._clean_row(
        {
            "report_date": r.get("日期"),
            "roe": r.get("净资产收益率(%)"),
            "net_profit_margin": r.get("销售净利率(%)"),
            "gross_margin": r.get("销售毛利率(%)"),
            "debt_ratio": r.get("资产负债率(%)"),
            "current_ratio": r.get("流动比率"),
        }
    )


def _dividend_a_row(row) -> dict:
    """Sina splits its per-ten-share plan across bonus shares, transfers and pre-tax cash."""
    plan = row.get("分红方案")
    if not isinstance(plan, str) or not plan.strip():
        parts = [
            f"{label}{amount:.15g}{unit}"
            for field, label, unit in (("送股", "送", "股"), ("转增", "转增", "股"), ("派息", "派", "元（税前）"))
            if (amount := finite_float(row.get(field))) is not None
        ]
        plan = "每10股" + "、".join(parts) if parts else None
        status = row.get("进度")
        if plan and isinstance(status, str) and status.strip():
            plan += f"，{status.strip()}"
    return providers._clean_row({"year": row.get("报告期"), "plan": plan, "record_date": row.get("股权登记日")})


def _cached_frame(key, fetch):
    import pandas as pd

    rows = cached(key, DAY, lambda: [providers._clean_row(r) for r in fetch().to_dict("records")])
    return pd.DataFrame(rows)


def _basic_info_a(symbol: str) -> dict:
    """Use the quote exchange for Eastmoney stock/get. Shanghai ETFs also need market 1."""
    secid = providers._em_secid(symbol)
    params = {"secid": secid, "fields": "f57,f58,f84,f85,f116,f117,f127,f189", "fltt": 2, "invt": 2}
    body = providers._akshare_retry(providers._get_json, "stock/get", params)
    if isinstance(body, dict) and body.get("rc") in (100, "100") and not body.get("data"):
        return {}  # An unknown listing must not mark the whole source down.
    row = providers._eastmoney_data(body, "stock info")
    if not isinstance(row, dict) or row.get("f57") != secid[2:]:
        return {}
    listing_date = providers._sanitize(row.get("f189"))
    result = providers._clean_row(
        {
            "name": row.get("f58"),
            "industry": row.get("f127"),
            "listing_date": str(listing_date) if listing_date is not None else "",
            "total_shares": row.get("f84"),
            "float_shares": row.get("f85"),
            "total_market_cap": row.get("f116"),
            "float_market_cap": row.get("f117"),
        }
    )
    if any(providers._has_text(result[key]) for key in ("name", "industry", "listing_date")):
        return result
    if any(
        finite_float(result[key]) is not None
        for key in ("total_shares", "float_shares", "total_market_cap", "float_market_cap")
    ):
        return result
    return {}


def _etf_nav_a(symbol: str) -> dict:
    import akshare as ak

    def fetch():
        # AKShare 1.20.41 renamed this endpoint. Python 3.10 still uses the previous name.
        end = providers._cn_now()
        df = providers._akshare_retry(
            getattr(ak, "fund_exchange_nav_hist_em", None) or ak.fund_etf_fund_info_em,
            fund=symbol,
            start_date=(end - timedelta(days=30)).strftime("%Y%m%d"),
            end_date=end.strftime("%Y%m%d"),
        )
        if df is None or df.empty:
            return {}
        latest = df.iloc[-1]
        nav, accumulated = latest.get("单位净值"), latest.get("累计净值")
        if first_finite(nav, accumulated) is None:
            return {}
        result = providers._clean_row({"nav": nav, "accumulated_nav": accumulated})
        nav_date = providers._sanitize(latest.get("净值日期"))
        if nav_date is not None:
            result["nav_date"] = str(nav_date)[:10]
        return result

    return cached(f"etf-basic-nav:v2:{symbol}", DAY, fetch)


def _yf_info(symbol, ticker):

    def fetch():
        info = ticker.info
        if not isinstance(info, dict) or not any(
            info.get(k) for k in ("shortName", "longName", "currency", "exchange")
        ):
            raise ValueError("Yahoo basic information unavailable")
        return info

    return cached(f"yf-basic-info:{providers._yf_hk_symbol(symbol)}", DAY, fetch)


def _financials_a_frame(symbol, periods=1, annual=False):
    """Sina serves one page per report year, and akshare's default start_year=1900 walks every year
    since listing (~30 requests). Start at the current year and step back only until `periods` rows exist."""
    import akshare as ak
    import pandas as pd

    symbol = _canonical_symbol(symbol)
    year = providers._cn_now().year
    # This year's annual report never exists within this year; one step back covers reports not yet out.
    first = year - periods if annual else year - -(-periods // 4) + 1
    for start in (first, first - 1):
        df = _cached_frame(
            f"financial-source:{symbol}:{start}",
            lambda start=start: providers._akshare_retry(
                ak.stock_financial_analysis_indicator, symbol=symbol, start_year=str(start)
            ),
        )
        dates = df["日期"].astype(str) if "日期" in df.columns else pd.Series(dtype=str)
        if (dates.str.endswith("12-31").sum() if annual else len(dates)) >= periods:
            break
    return df.sort_values("日期", ascending=False) if "日期" in df.columns else df


def financials_a(symbol: str, periods: int = 1, annual: bool = False) -> dict:
    try:
        df = _financials_a_frame(symbol, periods, annual)
        if annual and not df.empty:
            df = df[df["日期"].astype(str).str.endswith("12-31")]
        if df is None or df.empty:
            # error + note coexist (additive): consumers check either key
            return {"symbol": symbol, "error": "No financial data", "note": "No financial data"}
        result = {"symbol": symbol, **_financials_a_row(df.iloc[0])}
        if periods > 1:
            result["periods"] = [_financials_a_row(r) for r in df.head(periods).to_dict("records")]
            result["available_periods"] = len(result["periods"])
        return result
    except Exception:
        return {"symbol": symbol, "error": "Financial data unavailable", "note": "Financial data unavailable"}


def _yf_financial_periods(t, periods: int) -> list:
    """Best-effort annual history from yfinance's income statement (t.info is a
    snapshot only). Silent [] on any failure — multi-period is a bonus, never a blocker."""
    try:
        fin = t.financials
        if fin is None or fin.empty:
            return []
        rows = []
        for col in list(fin.columns)[:periods]:
            revenue = providers._sanitize(providers._parse_float(fin[col].get("Total Revenue")))
            profit = providers._sanitize(providers._parse_float(fin[col].get("Net Income")))
            gross = providers._sanitize(providers._parse_float(fin[col].get("Gross Profit")))
            rows.append(
                providers._clean_row(
                    {
                        "period_end": col,
                        "total_revenue": revenue,
                        "net_income": profit,
                        "net_profit_margin": profit / revenue * 100
                        if profit is not None and revenue and revenue > 0
                        else None,
                        "gross_margin": gross / revenue * 100
                        if gross is not None and revenue and revenue > 0
                        else None,
                    }
                )
            )
        return rows
    except Exception:
        return []


def financials_yf(symbol: str, periods: int = 1, annual: bool = False) -> dict:
    import yfinance as yf

    t = yf.Ticker(providers._yf_hk_symbol(symbol))
    warnings = []
    try:
        info = _yf_info(symbol, t)
    except Exception:
        info = {}
        warnings.append("Yahoo snapshot unavailable")
    result = providers._clean_row(
        {
            "symbol": symbol,
            "name": info.get("shortName"),
            "currency": info.get("financialCurrency"),
            "market_cap": info.get("marketCap"),
            "market_cap_currency": info.get("currency"),
            "pe": info.get("trailingPE"),
            "forward_pe": info.get("forwardPE"),
            "pb": info.get("priceToBook"),
            "total_revenue": info.get("totalRevenue"),
            "net_income": info.get("netIncomeToCommon"),
            "profit_margin": info.get("profitMargins"),
            "roe": info.get("returnOnEquity"),
            "debt_to_equity": info.get("debtToEquity"),
            "dividend_yield": info.get("dividendYield"),
            "snapshot_units": {
                "pe": "trailing",
                "roe": "ratio",
                "profit_margin": "ratio",
                "debt_to_equity": "percent",
                "dividend_yield": "ratio",
            },
        }
    )
    if warnings:
        result["warnings"] = warnings
    if periods > 1 or (annual and detect_market(symbol) == "HK"):
        history = cached(
            f"yf-income-history:{providers._yf_hk_symbol(symbol)}", DAY, lambda: _yf_financial_periods(t, 40)
        )[:periods]
        if detect_market(symbol) == "HK" and annual:
            try:
                import akshare as ak

                hk_symbol = require_hk_code(symbol)
                df = _cached_frame(
                    f"hk-annual-indicators:{hk_symbol}",
                    lambda: providers._akshare_retry(
                        ak.stock_financial_hk_analysis_indicator_em, symbol=hk_symbol, indicator="年度"
                    ),
                )
                if df.empty:
                    raise ValueError("HK annual indicators unavailable")
                if df is not None and not df.empty:
                    df = df.sort_values("REPORT_DATE", ascending=False)
                    history = [
                        providers._clean_row(
                            {
                                "report_date": str(r.get("REPORT_DATE"))[:10],
                                "roe": r.get("ROE_AVG"),
                                "gross_margin": r.get("GROSS_PROFIT_RATIO"),
                                "net_profit_margin": r.get("NET_PROFIT_RATIO"),
                                "currency": r.get("CURRENCY"),
                            }
                        )
                        for r in df.head(periods).to_dict("records")
                    ]
            except Exception:
                result.setdefault("warnings", []).append(
                    "HK annual indicators unavailable; available Yahoo history retained"
                )
        if history:
            result["periods"] = history
            result["available_periods"] = len(history)
            result["requested_periods"] = periods
            result["history_units"] = {"roe": "percent", "gross_margin": "percent", "net_profit_margin": "percent"}
    if not info and not result.get("periods"):
        result["error"] = "Financial data unavailable"
    return result


def _yf_financial_symbol(symbol: str) -> str:
    if detect_market(symbol) == "A":
        code = _cn_code(symbol)
        if code.startswith("bj"):
            raise ValueError("Yahoo has no Beijing Stock Exchange statements")
        return f"{code[2:]}.{'SS' if code.startswith('sh') else 'SZ'}"
    return providers._yf_hk_symbol(symbol)


def _yf_dcf_inputs(symbol: str, periods: int, *, desktop=False) -> dict:
    import yfinance as yf

    ticker = yf.Ticker(_yf_financial_symbol(symbol))
    tables = [ticker.income_stmt, ticker.cashflow, ticker.balance_sheet]
    warnings = []
    if any(table is None or table.empty for table in tables):
        warnings.append("Yahoo annual statements incomplete")
    try:
        # The desktop caches statements and quote together. The shared CLI caches info separately.
        info = ticker.info if desktop else _yf_info(symbol, ticker)
        currency, reason = info.get("financialCurrency"), "not reported"
    except Exception:
        info, currency, reason = {}, None, "request failed"
    if not currency:
        warnings.append(f"Yahoo financial currency unavailable ({reason}); rows cannot fill other sources")
    fields = {
        "revenue": (0, "Total Revenue"),
        "net_income": (0, "Net Income"),
        "consolidated_income": (0, "Net Income Including Noncontrolling Interests"),
        "gross_profit": (0, "Gross Profit"),
        "cost": (0, "Cost Of Revenue"),
        "interest": (0, "Interest Expense"),
        "eps": (0, "Diluted EPS"),
        "inventory": (2, "Inventory"),
        "accounts_receivable": (2, "Accounts Receivable"),
        "payables": (2, "Accounts Payable"),
        "total_assets": (2, "Total Assets"),
        "equity": (2, "Stockholders Equity"),
        "consolidated_equity": (2, "Total Equity Gross Minority Interest"),
        "short_debt": (2, "Current Debt"),
        "buybacks": (1, "Repurchase Of Capital Stock"),
        "issuance": (1, "Issuance Of Capital Stock"),
        "dividends": (1, "Cash Dividends Paid"),
        "stock_compensation": (1, "Stock Based Compensation"),
        "operating_income": (0, "Operating Income"),
        "pretax_income": (0, "Pretax Income"),
        "income_tax": (0, "Tax Provision"),
        "diluted_shares": (0, "Diluted Average Shares"),
        "operating_cash_flow": (1, "Operating Cash Flow"),
        "capital_expenditure": (1, "Capital Expenditure"),
        "depreciation_amortization": (1, "Depreciation And Amortization"),
        "cash": (2, "Cash And Cash Equivalents"),
        "lease_liabilities": (2, "Capital Lease Obligations"),
        "minority_interest": (2, "Minority Interest"),
        "shares_outstanding": (2, "Ordinary Shares Number"),
    }
    ends = sorted(
        {str(col)[:10] for table in tables if table is not None and not table.empty for col in table.columns},
        reverse=True,
    )[:periods]
    rows = []
    for end in ends:
        entry = {"period_end": end, "currency": currency}

        def cell(index, label, end=end):
            table = tables[index]
            column = next((col for col in getattr(table, "columns", []) if str(col)[:10] == end), None)
            return (
                providers._sanitize(providers._parse_float(table.loc[label, column]))
                if column is not None and label in table.index
                else None
            )

        for key, (index, label) in fields.items():
            value = cell(index, label)
            entry[key] = abs(value) if key == "capital_expenditure" and value is not None else value
        if entry["revenue"] is not None:
            entry["revenue_basis"] = "Total Revenue"
        elif (
            desktop
            and info.get("sector")
            and info["sector"] != "Financial Services"
            and cell(0, "Operating Revenue") is not None
        ):
            entry["revenue"] = cell(0, "Operating Revenue")
            entry["revenue_basis"] = "Operating Revenue"
        # Yahoo "Total Debt" adds lease liabilities; SEC/Lixinger total_debt excludes them.
        debt = [value for value in (cell(2, "Current Debt"), cell(2, "Long Term Debt")) if value is not None]
        entry["debt_incomplete"] = len(debt) != 2
        entry["total_debt"] = sum(debt) if not entry["debt_incomplete"] else None
        rows.append(entry)
    if not rows:
        raise ValueError("Yahoo annual statements unavailable")
    return {
        "source": "yfinance",
        "sector": info.get("sector"),
        "snapshot": {
            key: info.get(key)
            for key in (
                "trailingPE",
                "forwardPE",
                "priceToBook",
                "currency",
                "currentPrice",
                "marketCap",
                "regularMarketTime",
            )
        },
        "periods": rows,
        "warnings": warnings,
    }


DCF_FIELDS = (
    "revenue",
    "operating_income",
    "pretax_income",
    "income_tax",
    "operating_cash_flow",
    "capital_expenditure",
    "depreciation_amortization",
    "cash",
    "total_debt",
    "lease_liabilities",
    "minority_interest",
    "diluted_shares",
    "shares_outstanding",
)


def _fill_dcf_rows(result: dict, fallback: dict | None) -> dict:
    """Fill null primary fields from Yahoo for the same fiscal period and currency, recording each field's source."""
    for row in result["periods"]:
        match = None
        if fallback:
            end = datetime.fromisoformat(row["period_end"]).date()
            match = next(
                (
                    other
                    for other in fallback["periods"]
                    if abs((datetime.fromisoformat(other["period_end"]).date() - end).days) <= 10
                    and other.get("currency")
                    and other.get("currency") == row.get("currency")
                ),
                None,
            )
        sources = {}
        for key in DCF_FIELDS:
            # Yahoo leases are finance-lease-only "Capital Lease Obligations"; never mix them into another source.
            if row.get(key) is None and match and match.get(key) is not None and key != "lease_liabilities":
                row[key], sources[key] = match[key], fallback["source"]
                if key == "revenue" and match.get("revenue_basis"):
                    row["revenue_basis"] = match["revenue_basis"]
            elif row.get(key) is not None:
                sources[key] = result["source"]
            else:
                row[key] = None
        pretax, tax = row["pretax_income"], row["income_tax"]
        row["effective_tax_rate"] = tax / pretax if tax is not None and pretax and pretax > 0 else None
        row["field_sources"] = sources
        row["missing_fields"] = [key for key in DCF_FIELDS if row[key] is None]
    result["units"] = {"amounts": "reported currency units", "shares": "shares", "effective_tax_rate": "ratio"}
    return result


def _dcf_inputs(symbol: str, periods: int) -> dict:
    market = detect_market(symbol)
    if market not in ("A", "HK", "US"):
        return {"error": "DCF inputs support A, HK and US stocks only"}
    warnings, primary = [], None
    if market == "US" or os.environ.get("LIXINGER_TOKEN"):
        label = "SEC companyfacts" if market == "US" else f"Lixinger {market}"
        try:
            if market == "US":
                import sec_edgar

                primary = sec_edgar.dcf_inputs(symbol, periods)
            else:
                import lixinger

                code = _cn_code(symbol)[2:] if market == "A" else require_hk_code(symbol)
                primary = lixinger.dcf_inputs("cn" if market == "A" else "hk", code, periods)
        except Exception as e:
            warnings.append(f"{label} unavailable: {error_message(e)}; Yahoo fallback used")
    try:
        yahoo = _yf_dcf_inputs(symbol, periods)
    except Exception as e:
        if primary is None:
            return {"error": f"DCF inputs unavailable: {error_message(e)}", "warnings": warnings}
        yahoo = None
        warnings.append(f"Yahoo fill unavailable: {error_message(e)}")
    result = _fill_dcf_rows(primary or yahoo, yahoo if primary else None)
    if yahoo:
        warnings.append("Yahoo standardized annual statements; verify against filings before valuation.")
        if primary:
            warnings.extend(yahoo["warnings"])
        else:
            warnings.append("lease_liabilities is Yahoo Capital Lease Obligations (may omit operating leases).")
    result["warnings"] = warnings + result["warnings"]
    return result


@contextlib.contextmanager
def _quiet_yfinance():
    # yfinance logs full HTTP response bodies even when it returns empty tables.
    logger = logging.getLogger("yfinance")
    thread = threading.get_ident()

    def other_thread(record):
        return record.thread != thread

    logger.addFilter(other_thread)
    try:
        yield
    finally:
        logger.removeFilter(other_thread)


def cmd_financials(args):
    with _quiet_yfinance():
        return _financials(args)


def _analyst_consensus(symbol, cutoff, **options):
    from _consensus import consensus

    market = detect_market(symbol)
    code = _cn_code(symbol) if market == "A" else symbol
    return consensus(code, market, _yf_financial_symbol, cutoff, providers._tushare, **options)


def _financials(args):
    if is_index_symbol(args.symbol):
        return {"error": "Financial statements require a stock symbol"}
    periods = getattr(args, "periods", 1)
    if not 1 <= periods <= 40:
        return {"error": f"periods must be between 1 and 40, got {periods}"}
    annual = getattr(args, "annual", False)
    market = detect_market(args.symbol)
    as_of = getattr(args, "as_of", None)
    if as_of is not None:
        try:
            as_of_day = date.fromisoformat(as_of)
            if as_of_day.isoformat() != as_of or as_of_day > datetime.now(timezone.utc).date():
                raise ValueError
        except (TypeError, ValueError):
            return {"error": "as_of must be YYYY-MM-DD, no later than today (UTC)"}
    cutoff = getattr(args, "consensus_as_of", None)
    if cutoff is not None:
        try:
            day = date.fromisoformat(cutoff)
            if day.isoformat() != cutoff or day > datetime.now(timezone.utc).date():
                raise ValueError
        except (TypeError, ValueError):
            return {"error": "consensus_as_of must be YYYY-MM-DD, no later than today (UTC)"}
    if as_of is not None and cutoff is not None and cutoff > as_of:
        return {"error": "consensus_as_of cannot be later than as_of"}
    if as_of is not None and getattr(args, "include_dcf_inputs", False):
        return {"error": "include_dcf_inputs is not supported with as_of (DCF inputs are not point-in-time)"}
    if as_of is not None and market == "US":
        try:
            from sec_edgar import pit_financials

            pit = pit_financials(args.symbol, as_of=as_of, periods=periods, annual=annual)
            result = {
                "symbol": args.symbol,
                "name": pit.get("name"),
                "source": pit["source"],
                "currency": pit["currency"],
                "as_of": as_of,
                "report_date": pit["periods"][0]["report_date"] if pit["periods"] else None,
                "periods": pit["periods"],
                "available_periods": len(pit["periods"]),
                "pit": pit,
                "warnings": list(pit.get("warnings", [])),
            }
        except Exception as e:
            result = {"error": error_message(e)}
    else:
        raw_result = _financials_without_dcf(args, periods, annual, market)
        if as_of is not None and "error" not in raw_result:
            raw_periods = raw_result.get("periods")
            if raw_periods is None:
                raw_periods = [raw_result] if raw_result.get("report_date") else []
            has_disclosure_dates = any(isinstance(row, dict) and row.get("disclosure_date") for row in raw_periods)
            base_warnings = list(raw_result.get("warnings") or [])
            if has_disclosure_dates:
                filtered = [
                    row
                    for row in raw_periods
                    if isinstance(row, dict) and row.get("disclosure_date") and row["disclosure_date"] <= as_of
                ][:periods]
                pit_info = {
                    "as_of": as_of,
                    "pit_status": "disclosure_date_filtered_no_revision_history",
                    "periods_before_filter": len(raw_periods),
                    "periods_after_filter": len(filtered),
                    "subsequent_revisions": [],
                    "warnings": [
                        "Filtered by disclosure_date <= as_of; provider returns latest restated figures and does not expose pre-restatement filing history."
                    ],
                }
            else:
                filtered = []
                pit_info = {
                    "as_of": as_of,
                    "pit_status": "restated_only_unavailable",
                    "periods_before_filter": len(raw_periods),
                    "periods_after_filter": 0,
                    "subsequent_revisions": [],
                    "warnings": [
                        f"Point-in-time financials as of {as_of} are unavailable for market {market} from current free provider (no disclosure_date or filing revision history); restated latest periods and top-level snapshot fields were withheld to prevent look-ahead bias."
                    ],
                }
            # Rebuild a clean dict so latest top-level snapshot metrics never leak past as_of.
            result = {
                "symbol": raw_result.get("symbol", args.symbol),
                **({"name": raw_result["name"]} if raw_result.get("name") is not None else {}),
                **({"source": raw_result["source"]} if raw_result.get("source") is not None else {}),
                **({"currency": filtered[0]["currency"]} if filtered and filtered[0].get("currency") else {}),
                **{
                    key: raw_result[key]
                    for key in ("history_units", "accounting_basis")
                    if filtered and key in raw_result
                },
                "as_of": as_of,
                "report_date": filtered[0].get("report_date") if filtered else None,
                "periods": filtered,
                "available_periods": len(filtered),
                "pit": pit_info,
                "warnings": base_warnings + pit_info["warnings"],
            }
        else:
            result = raw_result
    if getattr(args, "include_dcf_inputs", False) and "error" not in result:
        result["dcf_inputs"] = _dcf_inputs(args.symbol, periods)
    if cutoff or getattr(args, "include_consensus", False):
        result["consensus"] = _analyst_consensus(args.symbol, cutoff or as_of)
        if "error" in result and "error" not in result["consensus"]:
            result["financials_error"] = result.pop("error")
            result["symbol"] = args.symbol
    return result


def _financials_without_dcf(args, periods, annual, market):
    try:
        if market == "HK":
            if os.environ.get("LIXINGER_TOKEN"):
                try:
                    from lixinger import financials_hk

                    historical = getattr(args, "as_of", None) is not None
                    result = {
                        "symbol": args.symbol,
                        **financials_hk(require_hk_code(args.symbol), None if historical else periods, annual),
                    }
                    if historical:
                        return result
                    snapshot = financials_yf(args.symbol, 1, False)
                    result.update(
                        {
                            key: value
                            for key, value in snapshot.items()
                            if key not in ("warnings", "error") and (not snapshot.get("error") or value is not None)
                        }
                    )
                    result["snapshot_available"] = not snapshot.get("error")
                    result["snapshot_source"] = "yfinance" if result["snapshot_available"] else None
                    if result["snapshot_available"]:
                        result["report_date"] = snapshot.get("report_date")
                    if snapshot.get("warnings"):
                        result.setdefault("warnings", []).extend(snapshot["warnings"])
                    return result
                except Exception:
                    warning = "Lixinger HK unavailable (permissions/company type/provider); existing sources retained"
            else:
                warning = "LIXINGER_TOKEN not configured; extended HK financial history unavailable"
            result = financials_yf(args.symbol, periods, annual)
            result.setdefault("warnings", []).append(warning)
            result.setdefault("source", "yfinance/eastmoney")
            if len(result.get("periods", [])) < periods:
                result["warnings"].append("Requested HK financial history incomplete")
            return result
        return (
            financials_a(args.symbol, periods, annual) if market == "A" else financials_yf(args.symbol, periods, annual)
        )
    except Exception as e:
        return {"error": error_message(e)}
