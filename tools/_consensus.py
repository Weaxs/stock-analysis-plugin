"""Analyst estimates. Keep periods, currencies and evidence separate by provider."""

import math
import os
import re
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from _stock_codes import _A_INDEX_RE
from _subproc import http_get


def _number(value):
    if isinstance(value, bool):
        return None
    try:
        value = float(value)
    except (ValueError, TypeError, OverflowError):
        return None
    return value if math.isfinite(value) else None


def _estimate(source, period, metric, mean, count, currency, basis=None, as_of=None):
    mean, count = _number(mean), _number(count)
    if mean is None or (count is not None and (count <= 0 or not count.is_integer())):
        return None
    return {
        "source": source,
        "period": period,
        "metric": metric,
        "mean": mean,
        "count": int(count) if count else None,
        "currency": currency if isinstance(currency, str) else None,
        "basis": basis if isinstance(basis, str) else None,
        "as_of": as_of,
    }


def _yahoo(symbol, warnings):
    import yfinance as yf

    ticker = yf.Ticker(symbol)
    estimates = []
    for metric, prop in (("eps", "earnings_estimate"), ("revenue", "revenue_estimate")):
        try:
            table = getattr(ticker, prop).to_dict("index")
            for period, record in table.items():
                row = _estimate(
                    "yfinance",
                    period,
                    metric,
                    record.get("avg"),
                    record.get("numberOfAnalysts"),
                    record.get("currency"),
                    record.get("methodology"),
                )
                if row:
                    estimates.append(row)
            if not any(row["metric"] == metric for row in estimates):
                raise ValueError("no usable estimates")
        except Exception:
            warnings.append(f"yfinance {metric} unavailable")
    try:
        trends = ticker.eps_trend.to_dict("index")
        for row in estimates:
            if row["metric"] == "eps" and row["period"] in trends:
                trend = trends[row["period"]]
                if any(
                    trend.get(k) and row[field] and trend[k] != row[field]
                    for k, field in (("currency", "currency"), ("methodology", "basis"))
                ):
                    warnings.append("yfinance EPS trend basis differs")
                    continue
                row["trend"] = {k: _number(trend.get(k)) for k in ("7daysAgo", "30daysAgo", "60daysAgo", "90daysAgo")}
    except Exception:
        warnings.append("yfinance EPS trend unavailable")
    return estimates


def _ths(symbol, warnings):
    estimates = []
    for metric, indicator, scale in (("eps", "预测年报每股收益", 1), ("net_income", "预测年报净利润", 100_000_000)):
        try:
            import akshare as ak

            table = ak.stock_profit_forecast_ths(symbol=symbol[-6:], indicator=indicator)
            for record in table.to_dict("records"):
                year = str(record["年度"])
                mean = _number(record["均值"])
                if len(year) == 4 and year.isdigit() and mean is not None:
                    row = _estimate("ths", f"FY{year}", metric, mean * scale, record.get("预测机构数"), "CNY")
                    if row:
                        estimates.append(row)
        except Exception:
            warnings.append(f"ths {metric} unavailable")
    return estimates


def _fiscal(symbol, cutoff):
    params = {"ticker": symbol.upper(), "history": "true" if cutoff else "false"}
    response = http_get(
        "https://api.fiscal.ai/v1/company/estimates/street",
        params=params,
        headers={"X-Api-Key": os.environ["FISCAL_API_KEY"]},
        timeout=10,
        allow_redirects=False,
    )
    response.raise_for_status()
    payload = response.json()
    exchange, _, ticker = payload["companyKey"].partition("_")
    if ticker.upper() != symbol.upper() or exchange not in {"NASDAQ", "NYSE", "AMEX", "NYSEARCA", "NYSEAMERICAN"}:
        raise ValueError("unexpected listing")
    metrics = {"analyst_eps": "eps", "analyst_revenue": "revenue"}
    latest = {}
    for entry in payload["history" if cutoff else "data"]:
        period = entry["periodId"]
        if not isinstance(period, str) or not period:
            continue
        values = {entry["metricId"]: entry} if cutoff else entry["metricsValues"]
        for key, metric in metrics.items():
            item = values.get(key)
            if not item or not item.get("asOf"):
                continue
            day = date.fromisoformat(item["asOf"]).isoformat()
            if cutoff and day > cutoff:
                continue
            row = _estimate(
                "fiscal.ai",
                period,
                metric,
                item.get("mean"),
                item.get("numEstimates"),
                payload["currency"],
                payload.get("epsBasis") if metric == "eps" else None,
                day,
            )
            # A withdrawal supersedes the prior estimate even when its new mean is null.
            if (period, metric) not in latest or day > latest[period, metric][0]:
                latest[period, metric] = (day, row)
    return [row for _, row in latest.values() if row]


def _china_time(value):
    stamp = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    return stamp.astimezone(ZoneInfo("Asia/Shanghai")).replace(tzinfo=None) if stamp.tzinfo else stamp


def _rqdata(symbol, end):
    import pandas as pd
    import rqdatac

    exchange = {"sh": "XSHG", "sz": "XSHE", "bj": "BJSE"}[symbol[:2]]
    code = f"{symbol[2:]}.{exchange}"
    metrics = {"eps": "eps", "net_profit": "net_income", "operating_revenue": "revenue"}
    fields = {f"comp_con_{key}_t{i}": (metric, i) for key, metric in metrics.items() for i in range(1, 4)}
    rqdatac.init(
        uri=os.environ["RQDATAC_CONF"],
        connect_timeout=5,
        timeout=10,
        auto_load_plugins=False,
        enable_bjse=exchange == "BJSE",
    )
    table = rqdatac.consensus.get_comp_indicators(
        code,
        start_date=(end - timedelta(days=30)).isoformat(),
        end_date=end.isoformat(),
        fields=list(fields),
        report_range=3,
    )
    if table is None:
        return []
    for (ticker, stamp), record in table.sort_index(ascending=False).iterrows():
        if ticker != code or pd.isna(stamp):
            continue
        try:
            snapshot = _china_time(stamp).date()
            available = snapshot
            for key in ("create_tm", "rice_create_tm"):
                if pd.notna(record.get(key)):
                    available = max(available, _china_time(record[key]).date())
        except (TypeError, ValueError, OverflowError):
            continue
        if available > end:
            continue
        # Select the snapshot before inspecting its values. Never revive withdrawn estimates.
        year = _number(record.get("report_year_t"))
        if year is None or not year.is_integer():
            return []
        year = int(year)
        rows = []
        for field, (metric, offset) in fields.items():
            row = _estimate(
                "rqdata", f"FY{year + offset}", metric, record.get(field), None, "CNY", as_of=available.isoformat()
            )
            if row:
                row["snapshot_date"] = snapshot.isoformat()
                row["unit"] = "CNY/share" if metric == "eps" else "provider_native"
                rows.append(row)
        return rows
    return []


def _reports(symbol, end, tushare, warnings):
    code = f"{symbol[2:]}.{symbol[:2].upper()}"
    start = end - timedelta(days=179)
    fields, items = tushare(
        "report_rc",
        {"ts_code": code, "start_date": start.strftime("%Y%m%d"), "end_date": end.strftime("%Y%m%d")},
        "ts_code,report_date,org_name,quarter,eps,op_rt,np,create_time",
    )
    if len(items) >= 3000:
        warnings.append("Tushare report limit reached. Incomplete sample excluded.")
        return []
    latest = {}
    for item in items:
        record = dict(zip(fields, item, strict=True))
        org = (record.get("org_name") or "").strip()
        quarter = record.get("quarter") or ""
        if record.get("ts_code") != code or not org or not re.fullmatch(r"[0-9]{4}Q4", quarter):
            continue
        try:
            day = datetime.strptime(record["report_date"], "%Y%m%d").date()
            updated = _china_time(record["create_time"])
        except (KeyError, TypeError, ValueError):
            continue
        if not start <= day <= end or updated.date() > end:
            continue
        # Keep a single report per institution and fiscal year, including withdrawn fields.
        key = (org, quarter)
        if key not in latest or (day, updated) > latest[key][:2]:
            latest[key] = (day, updated, record)
    samples = defaultdict(list)
    for (_, quarter), (day, updated, record) in latest.items():
        for field, metric, scale in (("eps", "eps", 1), ("op_rt", "revenue", 10000), ("np", "net_income", 10000)):
            value = _number(record.get(field))
            if value is not None:
                samples[quarter, metric].append((value * scale, max(day, updated.date())))
    rows = []
    for (quarter, metric), sample in sorted(samples.items()):
        mean = math.fsum(v for v, _ in sample) / len(sample)
        row = _estimate(
            "tushare",
            "FY" + quarter[:4],
            metric,
            mean,
            len(sample),
            "CNY",
            as_of=max(day for _, day in sample).isoformat(),
        )
        if row:
            row.update(method="reconstructed", window_start=start.isoformat(), window_end=end.isoformat())
            rows.append(row)
    return rows


def consensus(symbol, market, yf_symbol, cutoff, tushare, *, include_trends=False):
    if _A_INDEX_RE.fullmatch(symbol) or symbol.startswith("^"):
        return {"error": "Analyst estimates require a stock"}
    warnings, estimates = [], []
    if market == "US" and os.environ.get("FISCAL_API_KEY"):
        try:
            estimates = _fiscal(symbol, cutoff)
            if not estimates:
                warnings.append("Fiscal.ai returned no usable estimates")
        except Exception:
            warnings.append("Fiscal.ai unavailable")
    result = {"warnings": warnings}
    if estimates:
        result["attribution"] = "Data provided by Zacks Investment Research, Inc., www.zacksdata.com"
    if market == "A":
        end = date.fromisoformat(cutoff) if cutoff else datetime.now(ZoneInfo("Asia/Shanghai")).date()
        if os.environ.get("RQDATAC_CONF"):
            try:
                estimates = _rqdata(symbol, end)
                if not estimates:
                    warnings.append("RQData returned no usable estimates")
            except Exception:
                warnings.append("RQData unavailable. Check rqdatac installation and consensus permission.")
        if os.environ.get("TUSHARE_TOKEN"):
            try:
                reports = _reports(symbol, end, tushare, warnings)
                if reports:
                    estimates.extend(reports)
                    warnings.append(
                        "Tushare means reconstructed from 180 days of broker reports, not archived consensus."
                    )
                else:
                    warnings.append("Tushare returned no usable estimates")
            except Exception:
                warnings.append("Tushare report_rc unavailable. Check permissions.")
    if cutoff:
        result["requested_as_of"] = cutoff
        if not estimates:
            result["error"] = "No dated consensus available. Check A/US coverage, cutoff and provider permissions."
    elif market == "A" or not estimates or include_trends:
        try:
            estimates += _yahoo(yf_symbol(symbol), warnings)
        except Exception:
            warnings.append("yfinance unavailable")
        if market == "A":
            estimates.extend(_ths(symbol, warnings))
        if not estimates:
            result["error"] = "No analyst estimates available"
    result["estimates"] = estimates
    result["fetched_at"] = datetime.now(timezone.utc).isoformat()
    return result
