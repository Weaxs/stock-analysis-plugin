import json
import subprocess
import sys
from pathlib import Path

import pandas as pd
import pytest

from tools import stock_data


def test_statement_coverage(monkeypatch):
    from types import SimpleNamespace

    import yfinance

    col = pd.Timestamp("2025-12-31")
    ticker = SimpleNamespace(
        income_stmt=pd.DataFrame({col: {"Operating Revenue": 100, "Net Income": 12}}),
        cashflow=pd.DataFrame({col: {"Operating Cash Flow": 14, "Capital Expenditure": -4}}),
        balance_sheet=pd.DataFrame({col: {"Inventory": 20, "Accounts Receivable": 10}}),
    )
    monkeypatch.setattr(yfinance, "Ticker", lambda _: ticker)
    ticker.info = {"financialCurrency": "USD", "sector": "Technology"}
    row = stock_data._yf_dcf_inputs("AAPL", 5, desktop=True)["periods"][0]
    assert row["revenue"] == 100 and row["revenue_basis"] == "Operating Revenue"
    assert row["inventory"] == 20 and row["net_income"] == 12 and row["accounts_receivable"] == 10
    assert row["capital_expenditure"] == 4


def test_shared_dcf_does_not_promote_operating_revenue(monkeypatch):
    from types import SimpleNamespace

    import yfinance

    col = pd.Timestamp("2025-12-31")
    ticker = SimpleNamespace(
        income_stmt=pd.DataFrame({col: {"Operating Revenue": 100, "Net Income": 10}}),
        cashflow=pd.DataFrame({col: {"Operating Cash Flow": 14}}),
        balance_sheet=pd.DataFrame({col: {"Inventory": 20}}),
    )
    monkeypatch.setattr(yfinance, "Ticker", lambda _: ticker)
    monkeypatch.setattr(stock_data, "_yf_info", lambda *_: {"financialCurrency": "CNY", "sector": "Technology"})
    monkeypatch.delenv("LIXINGER_TOKEN", raising=False)
    yahoo = stock_data._dcf_inputs("600519", 1)
    primary = dict(source="primary", periods=[dict(period_end="2025-12-31", currency="CNY")])
    for result in (yahoo, stock_data._fill_dcf_rows(primary, yahoo)):
        row = result["periods"][0]
        assert row["revenue"] is None and "revenue" in row["missing_fields"]
        assert "revenue" not in row["field_sources"]
    ticker.income_stmt.loc["Total Revenue"] = [120]
    row = stock_data._dcf_inputs("600519", 1)["periods"][0]
    assert row["revenue"] == 120 and row["revenue_basis"] == "Total Revenue"


def run(payload, ok=True):
    result = subprocess.run(
        [sys.executable, str(Path(stock_data.__file__).with_name("stateless_analysis.py")), "desktop"],
        input=json.dumps(payload),
        text=True,
        capture_output=True,
        timeout=15,
    )
    assert (result.returncode == 0) == ok, result.stderr or result.stdout
    data = json.loads(result.stdout)
    assert ("error" not in data) == ok
    return data


def test_quality_and_missing_year():
    first = dict(
        period_end="2023-12-31", currency="USD", revenue=100, net_income=10, total_assets=100, equity=50, inventory=10
    )
    last = dict(
        first, period_end="2024-12-31", revenue=120, inventory=15, operating_cash_flow=12, capital_expenditure=4
    )
    result = run(dict(view="quality", periods=[last, first]))["periods"][-1]
    assert result["fcf"] == 8 and result["cash_conversion"] == 1.2
    assert result["roe"] == pytest.approx(20)
    assert result["inventory_growth_minus_revenue_pp"] == pytest.approx(30)
    last["period_end"] = "2025-12-31"
    assert run(dict(view="quality", periods=[first, last]))["periods"][-1]["roe"] is None


def test_price_and_earnings_bridge():
    series = [{"date": "2025-01-01", "close": 100, "pe": 20}, {"date": "2025-04-01", "close": 150, "pe": 25}]
    out = run(dict(view="bridge", series=series))
    assert out["eps_contribution"] == pytest.approx(0.2)
    assert out["multiple_contribution"] == pytest.approx(0.3)
    series[0]["pe"] = -2
    run(dict(view="bridge", series=series), False)


def test_event_release_cutoff():
    prices = [dict(date="2025-01-02", close=10), dict(date="2025-01-03", close=11)]
    report = dict(
        date="2025-01-03",
        period="FY2024",
        currency="USD",
        basis="GAAP",
        estimate=1,
        actual=1.2,
        as_of="2025-01-02",
        source="archive",
    )
    p = dict(view="events", symbol="AAPL", events=[report], stock=prices, benchmark=prices)
    result = run(p)
    assert result["events"][0]["surprise_pct"] == pytest.approx(20)
    assert result["pead_summary"]["by_surprise_bucket"]["beat"]["event_count"] == 1
    report["as_of"] = report["date"]
    run(p, False)


def test_event_china_uses_explicit_index():
    prices = [{"date": "2025-01-02", "close": 10}, {"date": "2025-01-03", "close": 11}]
    data = run(dict(view="events", symbol="600519", events=[dict(date="2025-01-03")], stock=prices, benchmark=prices))
    assert data["benchmark"] == "sh000300"


def test_retrospective_earnings_never_fabricates_consensus_date():
    prices = [{"date": "2025-01-02", "close": 10}, {"date": "2025-01-03", "close": 11}]
    reports = [dict(timestamp="2025-01-02T16:00:00-05:00", estimate=1, actual=1.1)]
    result = run(dict(view="earnings", symbol="AAPL", reports=reports, stock=prices, benchmark=prices))
    event = result["events"][0]
    assert event["effective_date"] == "2025-01-03"
    assert event["surprise_pct"] == pytest.approx(10)
    assert result["retrospective"] and "as_of" not in event


def test_nonrecurring_uses_parent_profit_and_matched_year():
    rows = [
        dict(period_end="2024-12-31", currency="CNY", net_income=100, parent_income=90, adjusted_income=81),
        dict(period_end="2025-12-31", currency="CNY", net_income=120, parent_income=100, adjusted_income=90),
    ]
    latest = run(dict(view="quality", periods=rows))["periods"][-1]
    assert latest["adjusted_growth"] == pytest.approx(100 / 9)
    assert latest["nonrecurring_share"] == pytest.approx(10)


def test_financials_do_not_substitute_operating_revenue_for_banks(monkeypatch):
    from types import SimpleNamespace

    import yfinance

    col = pd.Timestamp("2025-12-31")
    ticker = SimpleNamespace(
        income_stmt=pd.DataFrame({col: {"Operating Revenue": 100}}),
        cashflow=pd.DataFrame(),
        balance_sheet=pd.DataFrame({col: {"Current Debt": 4}}),
    )
    monkeypatch.setattr(yfinance, "Ticker", lambda _: ticker)
    ticker.info = {"financialCurrency": "USD", "sector": "Financial Services"}
    row = stock_data._yf_dcf_inputs("JPM", 5, desktop=True)["periods"][0]
    assert row["revenue"] is None
    assert row["debt_incomplete"] is True


def test_incomplete_debt_never_fills_dcf(monkeypatch):
    from types import SimpleNamespace

    import yfinance

    col = pd.Timestamp("2025-12-31")
    ticker = SimpleNamespace(
        income_stmt=pd.DataFrame({col: {"Total Revenue": 99}}),
        cashflow=pd.DataFrame(),
        balance_sheet=pd.DataFrame({col: {"Current Debt": 4}}),
    )
    monkeypatch.setattr(yfinance, "Ticker", lambda _: ticker)
    monkeypatch.setattr(stock_data, "_yf_info", lambda *_: {"financialCurrency": "HKD"})
    monkeypatch.delenv("LIXINGER_TOKEN", raising=False)
    data = stock_data._dcf_inputs("0700.HK", 1)
    row = data["periods"][0]
    assert row["total_debt"] is None and row["short_debt"] == 4
    assert "total_debt" in row["missing_fields"] and "total_debt" not in row["field_sources"]
    assert any("lease" in w for w in data["warnings"])
    primary = dict(source="primary", periods=[dict(period_end="2025-12-31", currency="HKD")])
    filled = stock_data._fill_dcf_rows(primary, data)["periods"][0]
    assert filled["total_debt"] is None and "total_debt" in filled["missing_fields"]


def test_desktop_cache_skips_failure_and_keeps_snapshot_time(monkeypatch, caplog):
    import logging
    from types import SimpleNamespace

    import _desktop_research as research
    import yfinance

    col = pd.Timestamp("2025-12-31")
    calls = []

    def ticker(symbol):
        calls.append(symbol)
        logging.getLogger("yfinance").error("MOCK_RAW_PROVIDER_RESPONSE")
        return SimpleNamespace(
            income_stmt=pd.DataFrame({col: {"Total Revenue": 123}}),
            cashflow=pd.DataFrame({col: {"Operating Cash Flow": 23}}),
            balance_sheet=pd.DataFrame({col: {"Current Debt": 4, "Long Term Debt": 0}}),
            info=dict(
                currency="USD", regularMarketTime=1767214800, financialCurrency="USD" if len(calls) > 1 else None
            ),
        )

    monkeypatch.setattr(yfinance, "Ticker", ticker)
    payload = dict(view="quality", symbol="AAPL")
    assert "error" in research.desktop(payload)
    second = research.desktop(payload)
    assert research.desktop(payload) == second
    assert calls == ["AAPL", "AAPL"]
    assert second["periods"][-1]["total_debt"] == 4
    assert second["snapshot"]["regularMarketTime"] == 1767214800
    assert "MOCK_RAW_PROVIDER_RESPONSE" not in caplog.text


def test_desktop_consensus_uses_exchange_and_retains_evidence(monkeypatch):
    import _desktop_research as research
    import stock_data as data

    monkeypatch.setenv("TUSHARE_TOKEN", "test")
    monkeypatch.delenv("RQDATAC_CONF", raising=False)
    codes = []

    def reports(api, params, fields):
        codes.append(params["ts_code"])
        return fields.split(","), [["600519.SH", "20250301", "券商", "2025Q4", 12, None, None, "2025-03-01 16:00"]]

    monkeypatch.setattr(data, "_tushare", reports)
    value = research.desktop(dict(view="expectations", symbol="600519", cutoff="2025-03-05"))
    assert codes == ["600519.SH"]
    assert value["estimates"][0]["mean"] == 12
    assert value["requested_as_of"] == "2025-03-05" and value["fetched_at"]
    assert any("reconstructed" in w for w in value["warnings"])
    monkeypatch.delenv("TUSHARE_TOKEN")
    empty = research.desktop(dict(view="expectations", symbol="600519", cutoff="2025-03-05"))
    assert not empty["estimates"] and "No dated consensus" in " ".join(empty["warnings"])


def test_current_fiscal_estimates_do_not_suppress_yahoo_trends(monkeypatch):
    import _consensus
    import _desktop_research as research

    monkeypatch.setenv("FISCAL_API_KEY", "test")
    monkeypatch.setattr(
        _consensus, "_fiscal", lambda *_: [dict(source="fiscal", metric="eps", period="FY2025", mean=2)]
    )
    monkeypatch.setattr(
        _consensus,
        "_yahoo",
        lambda *_: [dict(source="yfinance", metric="eps", period="0y", mean=1.9, trend={"7daysAgo": 1.8})],
    )
    monkeypatch.setattr(research, "history", lambda *_: {})
    assert [r["source"] for r in research.expectations("AAPL")["estimates"]] == ["fiscal", "yfinance"]
    assert [r["source"] for r in research.expectations("AAPL", "2025-01-02")["estimates"]] == ["fiscal"]


def test_quality_matches_consolidated_cash_flows_and_capital():
    a = dict(
        period_end="2024-12-31",
        currency="USD",
        revenue=100,
        revenue_basis="Total Revenue",
        net_income=4,
        consolidated_income=8,
        equity=50,
        minority_interest=50,
        total_assets=125,
        cash=10,
        total_debt=10,
        shares_outstanding=40,
        accounts_receivable=10,
    )
    b = dict(
        a,
        period_end="2025-12-31",
        revenue_basis="Operating Revenue",
        operating_income=10,
        operating_cash_flow=12,
        pretax_income=10,
        income_tax=2,
    )
    latest = run(dict(view="quality", periods=[a, b]))["periods"][-1]
    assert latest["roe"] == pytest.approx(8)
    assert latest["profit_growth"] == latest["share_growth"] == 0
    assert latest["sales_growth"] is None and latest["receivables_growth_minus_revenue_pp"] is None
    assert latest["roic"] == pytest.approx(8)
    assert latest["cash_conversion"] == pytest.approx(1.5)
    assert latest["accruals_to_avg_assets"] == pytest.approx(-4 / 125)
    assert latest["asset_turnover"] * latest["leverage"] * latest["net_margin"] == pytest.approx(latest["roe"])
    assert latest["receivable_days"] == pytest.approx(36.5)


def test_quality_does_not_infer_missing_balances_or_use_invalid_tax_rates():
    from _desktop_research import quality

    a = dict(
        period_end="2024-12-31",
        currency="USD",
        equity=50,
        total_debt=10,
        cash=10,
        consolidated_equity=100,
        net_income=4,
        consolidated_income=None,
        operating_cash_flow=8,
        operating_income=10,
        pretax_income=10,
        income_tax=2,
    )
    b = dict(a, period_end="2025-12-31")
    r = quality([a, b])[-1]
    assert r["roic"] == pytest.approx(8) and r["cash_conversion"] is None
    assert quality([a, dict(b, income_tax=11)])[-1]["roic"] is None
    assert quality([a, dict(b, consolidated_equity=None)])[-1]["roic"] is None
    assert quality([a, dict(b, cash=120)])[-1]["roic"] is None
    assert quality([a, dict(b, equity=-1)])[-1]["roe"] is None


def test_financial_sector_omits_industrial_cash_flow_signals(monkeypatch):
    from types import SimpleNamespace

    import _desktop_research as research
    import yfinance

    col = pd.Timestamp("2025-12-31")
    ticker = SimpleNamespace(
        income_stmt=pd.DataFrame({col: {"Net Income": 100, "Net Income Including Noncontrolling Interests": 105}}),
        cashflow=pd.DataFrame({col: {"Operating Cash Flow": -200, "Capital Expenditure": -2}}),
        balance_sheet=pd.DataFrame(
            {
                col: {
                    "Total Equity Gross Minority Interest": 450,
                    "Current Debt": 4,
                    "Long Term Debt": 5,
                    "Cash And Cash Equivalents": 2,
                }
            }
        ),
        info=dict(sector="Financial Services", currency="USD", financialCurrency="USD", marketCap=100),
    )
    monkeypatch.setattr(yfinance, "Ticker", lambda _: ticker)
    row = research.statements("JPM")["periods"][-1]
    assert row["net_income"] == 100 and row["consolidated_income"] == 105 and row["consolidated_equity"] == 450
    assert all(row.get(k) is None for k in ("fcf_yield", "fcf", "cash_conversion", "net_debt", "short_cover"))


@pytest.mark.parametrize(
    "currency,split,can_bridge",
    [("CNY", False, True), ("HKD", False, False), (None, False, False), ("CNY", True, False)],
)
def test_eps_trend_uses_market_dates_and_comparable_quote_units(monkeypatch, currency, split, can_bridge):
    from types import SimpleNamespace

    import _desktop_research as research
    import stock_data as data
    import yfinance

    estimate = dict(
        source="yfinance", period="0y", metric="eps", currency="CNY", basis="normalized", mean=6, trend={"7daysAgo": 5}
    )
    # 16:30 UTC is already Thursday in Hong Kong.
    monkeypatch.setattr(
        data, "_analyst_consensus", lambda *a, **kw: dict(estimates=[estimate], fetched_at="2025-03-12T16:30:00+00:00")
    )
    frame = pd.DataFrame(
        {"Close": [50, 100, 150], "Stock Splits": [0, 0, 2 if split else 0]},
        index=pd.to_datetime(["2025-03-05", "2025-03-06", "2025-03-12"]),
    )
    ticker = SimpleNamespace(history=lambda **kw: frame, history_metadata={"currency": currency})
    monkeypatch.setattr(yfinance, "Ticker", lambda _: ticker)
    result = research.expectations("0700.HK")
    change = result["changes"][0]
    assert change["previous_date"] == "2025-03-06"
    assert change["price_return"] == pytest.approx(0.5)
    assert change["old"] == 5 and change["new"] == 6
    if can_bridge:
        assert change["multiple_contribution"] == pytest.approx(0.3)
    else:
        assert change["multiple_contribution"] is change["eps_contribution"] is change["multiple_change"] is None
        assert result["warnings"]


def test_missing_prices_preserve_eps_revisions(monkeypatch):
    import _desktop_research as research
    import stock_data as data

    estimate = dict(
        source="yfinance", period="0y", metric="eps", currency="USD", basis="gaap", mean=6, trend={"7daysAgo": 5}
    )
    monkeypatch.setattr(
        data, "_analyst_consensus", lambda *a, **kw: dict(estimates=[estimate], fetched_at="2025-03-12T16:30:00+00:00")
    )

    def fail(*a, **kw):
        raise ValueError("MOCK_PROVIDER_BODY")

    monkeypatch.setattr(research, "history", fail)
    value = research.expectations("AAPL")
    assert value["warnings"] and "MOCK_PROVIDER_BODY" not in str(value)
    assert value["changes"][0]["eps_delta"] == 1 and value["changes"][0]["price_return"] is None


def test_loss_at_valuation_endpoint_does_not_backdate_bridge(monkeypatch):
    import _desktop_research as research
    import value_data

    dates = ["2025-03-10", "2025-03-11", "2025-03-12"]
    monkeypatch.setattr(research, "history", lambda *_: dict(zip(dates, [100, 120, 60])))
    rows = [dict(date=day, pe_ttm=pe) for day, pe in zip(dates, [20, 25, -10])]
    monkeypatch.setattr(value_data, "valuation_history", lambda _: dict(history=rows[::-1], source="test"))
    value = research.valuation("AAPL")
    assert [r["date"] for r in value["series"]] == dates
    assert value["series"][-1]["eps"] is None and value["price_return"] == pytest.approx(-0.4)
    assert value["multiple_contribution"] is value["eps_contribution"] is None
    rows[-1]["pe_ttm"] = 30
    rows[1]["pe_ttm"] = None
    value = research.valuation("AAPL")
    assert value["series"][1]["eps"] is None
    assert value["multiple_contribution"] + value["eps_contribution"] == pytest.approx(-0.4)


def test_events_use_price_returns_and_exclude_unfinished_bars(monkeypatch):
    from datetime import datetime
    from types import SimpleNamespace

    import _desktop_research as research
    import trading_calendar
    import yfinance

    adjusted = []

    def fetch(**kw):
        adjusted.append(kw["auto_adjust"])
        return pd.DataFrame({"Close": [10, 11, 12]}, index=pd.to_datetime(["2025-01-02", "2025-01-03", "2025-01-06"]))

    monkeypatch.setattr(yfinance, "Ticker", lambda *_: SimpleNamespace(history=fetch))
    monkeypatch.setattr(trading_calendar, "market_now", lambda *_: datetime(2025, 1, 6, 12))
    event = research.events(dict(view="events", symbol="AAPL", events=[dict(date="2025-01-03")]))["events"][0]
    assert adjusted == [False, False]
    assert next(w for w in event["windows"] if w["horizon"] == 1)["return_pct"] is None


def test_weekend_disclosures_share_one_effective_observation():
    prices = [dict(date=d, close=p) for d, p in [("2025-01-03", 100), ("2025-01-06", 115), ("2025-01-07", 105)]]
    report = dict(
        period="FY2024", currency="USD", basis="GAAP", estimate=1, actual=1.2, as_of="2025-01-02", source="archive"
    )
    payload = dict(
        view="events",
        symbol="AAPL",
        stock=prices,
        benchmark=prices,
        events=[dict(report, date="2025-01-04"), dict(report, date="2025-01-05", actual=1.5)],
    )
    out = run(payload)
    assert len(out["events"]) == 1
    assert out["events"][0]["event_date"] == "2025-01-05"
    assert out["events"][0]["effective_date"] == "2025-01-06"
    assert out["events"][0]["surprise_pct"] == pytest.approx(50)
    assert out["pead_summary"]["by_surprise_bucket"]["beat"]["horizons"]["1"]["samples"] == 1
    payload["events"] = [dict(report, date="2025-01-03", session="2025-01-06")]
    event = run(payload)["events"][0]
    assert event["event_date"] == "2025-01-03" and event["effective_date"] == "2025-01-06"
    payload["events"][0]["as_of"] = "2025-01-03"
    run(payload, False)


@pytest.mark.parametrize(
    "override", [{"period_type": "quarter", "period": "Q1 2025"}, {"basis": "adjusted"}, {"currency": "CNY"}]
)
def test_mixed_eps_samples_have_no_pooled_surprise_summary(override):
    from _desktop_research import events

    prices = [dict(date=f"2025-01-0{day}", close=10) for day in (2, 3, 6, 7)]
    report = dict(
        period="FY2024",
        period_type="annual",
        currency="USD",
        basis="GAAP",
        estimate=1,
        actual=1.2,
        as_of="2025-01-02",
        source="archive",
    )
    out = events(
        dict(
            view="events",
            symbol="AAPL",
            stock=prices,
            benchmark=prices,
            events=[dict(report, date="2025-01-03"), dict(report, date="2025-01-06", **override)],
        )
    )
    assert not out["pead_summary"]["by_surprise_bucket"] and out["comparison_warning"]
    assert all(e["surprise_pct"] == pytest.approx(20) for e in out["events"])


def test_rounded_earnings_use_provider_surprise_and_keep_release_day():
    prices = [dict(date="2025-01-02", close=10), dict(date="2025-01-03", close=11)]
    reports = [dict(timestamp="2025-01-02T16:00:00-05:00", estimate=1.25, actual=1.25, surprise_pct=0.18)]
    result = run(dict(view="earnings", symbol="AAPL", reports=reports, stock=prices, benchmark=prices))
    event = result["events"][0]
    assert event["event_date"] == "2025-01-02" and event["effective_date"] == "2025-01-03"
    assert event["surprise_pct"] == pytest.approx(0.18) and event["surprise_bucket"] == "beat"


def test_us_weekly_valuation_keeps_actual_last_session_and_filed_share_basis(monkeypatch):
    from types import SimpleNamespace

    import _desktop_research as research
    import sec_edgar
    import yfinance

    # July 4, 2025 was not a trading day. A Friday filing must not enter Thursday's valuation.
    closes = pd.DataFrame({"Close": [10, 12, 16]}, index=pd.to_datetime(["2025-06-27", "2025-07-03", "2025-07-09"]))
    ticker = SimpleNamespace(history=lambda **kwargs: closes, splits=pd.Series(dtype=float))
    facts = {
        "shares": [dict(end="2025-01-31", filed="2025-02-04", val=100)],
        "ttm_net_income": [
            dict(end="2024-12-31", filed="2025-02-04", val=50),
            dict(end="2025-06-30", filed="2025-07-04", val=80),
        ],
        "equity": [],
        "share_basis": "cover_shares_outstanding",
    }
    monkeypatch.setattr(yfinance, "Ticker", lambda symbol: ticker)
    monkeypatch.setattr(sec_edgar, "valuation_facts", lambda symbol: facts)
    result = research.valuation("AAPL")
    assert [r["date"] for r in result["series"]] == ["2025-06-27", "2025-07-03", "2025-07-09"]
    assert [r["pe"] for r in result["series"]] == [20, 24, 20]
    assert result["eps_contribution"] == pytest.approx(0.6)
    assert result["multiple_contribution"] == pytest.approx(0)
    assert result["sampling"] == "weekly" and result["share_basis"] == "cover_shares_outstanding"
    facts["share_basis"] = "weighted_diluted_shares"
    assert research.valuation("AAPL")["share_basis"] == "weighted_diluted_shares"

    # The SEC share count may combine classes with different per-share rights.
    for symbol in ("BRK.B", "BRK-B", "EXM"):
        facts["shares"][0]["combined_classes"] = symbol == "EXM"
        result = research.valuation(symbol)
        assert result["combined_classes"] and result["price_return"] == pytest.approx(0.6)
        assert result["eps_contribution"] is None and result["multiple_contribution"] is None
        assert all(row["pe"] is None and row["eps"] is None for row in result["series"])


def test_us_valuation_reports_missing_sec_identity_before_fetching_prices(monkeypatch):
    import _desktop_research as research
    import sec_edgar

    monkeypatch.delenv("SEC_USER_AGENT", raising=False)
    monkeypatch.setattr(sec_edgar, "valuation_facts", lambda symbol: sec_edgar.identity())
    monkeypatch.setattr(research, "history", lambda *_: pytest.fail("SEC unavailable, should skip price fetch"))
    assert research.valuation("AAPL")["reason"] == "missing_sec_identity"


def test_split_during_open_session_and_last_completed_weekly_close(monkeypatch):
    from datetime import datetime
    from types import SimpleNamespace

    import _desktop_research as research
    import sec_edgar
    import stock_data as data
    import trading_calendar
    import value_data
    import yfinance

    now = datetime(2025, 3, 12, 12)
    monkeypatch.setattr(trading_calendar, "market_now", lambda *_: now)
    monkeypatch.setattr(value_data, "market_now", lambda *_: now)
    closes = pd.DataFrame(
        {"Close": [100, 100, 100, 101], "Stock Splits": [0, 0, 0, 2]},
        index=pd.to_datetime(["2025-03-05", "2025-03-07", "2025-03-11", "2025-03-12"]),
    )
    ticker = SimpleNamespace(
        history=lambda **kwargs: closes,
        history_metadata={"currency": "USD"},
        splits=pd.Series([2], index=closes.index[-1:]),
    )
    monkeypatch.setattr(yfinance, "Ticker", lambda *_: ticker)
    facts = dict(
        shares=[dict(end="2025-01-31", filed="2025-02-04", val=100)],
        ttm_net_income=[dict(end="2024-12-31", filed="2025-02-04", val=1000)],
        equity=[],
        share_basis="cover_shares_outstanding",
    )
    monkeypatch.setattr(sec_edgar, "valuation_facts", lambda *_: facts)
    estimate = dict(metric="eps", period="0y", currency="USD", basis="gaap", mean=5, trend={"7daysAgo": 10})
    monkeypatch.setattr(
        data, "_analyst_consensus", lambda *a, **kw: dict(estimates=[estimate], fetched_at="2025-03-12T16:00:00+00:00")
    )
    assert research.valuation("AAPL")["series"][-1]["date"] == "2025-03-11"
    result = research.expectations("AAPL")
    change = result["changes"][0]
    assert change["current_date"] == "2025-03-11" and change["price_return"] == 0
    assert change["eps_contribution"] is None and change["multiple_contribution"] is None
    assert any("拆并股" in warning for warning in result["warnings"])


def test_same_day_disclosures_can_affect_different_sessions():
    prices = [dict(date=day, close=v) for day, v in (("2025-01-02", 10), ("2025-01-03", 11), ("2025-01-06", 9))]
    inputs = [dict(date="2025-01-03", session="2025-01-06"), dict(date="2025-01-03", session="2025-01-03")]
    events = run(dict(view="events", symbol="AAPL", stock=prices, benchmark=prices, events=inputs))["events"]
    assert [e["effective_date"] for e in events] == ["2025-01-03", "2025-01-06"]
    assert [e["input_index"] for e in events] == [1, 0]


def test_yahoo_research_uses_dash_for_us_share_classes():
    assert stock_data._yf_financial_symbol("BRK.B") == "BRK-B"
    assert stock_data._yf_financial_symbol("BRK.A") == "BRK-A"
    assert stock_data._yf_financial_symbol("BRK-A") == "BRK-A"
    assert stock_data._yf_financial_symbol("00700.HK") == "0700.HK"
    assert stock_data._yf_financial_symbol("000001") == "000001.SZ"


def test_class_share_snapshot_does_not_compare_wrong_book_value(monkeypatch):
    import _desktop_research as research
    import stock_data as provider

    snapshot = dict(currency="USD", priceToBook=0.001096, trailingPE=16.45)
    report = dict(
        periods=[dict(period_end="2025-12-31", currency="USD", net_income=100)],
        warnings=[],
        sector="Financial Services",
        source="yfinance",
        snapshot=snapshot,
    )
    monkeypatch.setattr(provider, "cached", lambda *args: report)
    for symbol in ("BRK-B", "BRK.B"):
        result = research.statements(symbol)
        assert result["snapshot"]["priceToBook"] is None
        assert result["class_share"] and result["snapshot"]["trailingPE"] == 16.45
    assert research.statements("JPM")["snapshot"]["priceToBook"] == 0.001096


def test_china_sales_margin_uses_matching_cny_statement(monkeypatch):
    import _desktop_research as research
    import stock_data as provider

    # The provider may include interest in total revenue but subtract only cost of sales.
    frame = pd.DataFrame({"指标": ["营业总收入", "毛利率"], "20251231": [110, 60], "20241231": [105, 0]})
    monkeypatch.setattr(provider, "_cached_frame", lambda *args: frame)
    row = dict(period_end="2025-12-31", currency="CNY", revenue=110, revenue_basis="Operating Revenue", gross_profit=70)
    rows = [row, dict(row, period_end="2024-12-31", revenue=105), dict(row, period_end="2023-12-31")]
    research.china_income("600519", rows)
    missing, zero, latest = research.quality(rows)
    assert latest["gross_margin"] == 60 and latest["gross_margin_basis"] == "AKShare"
    assert latest["revenue_scope"] == "营业总收入" and latest["sales_growth"] == pytest.approx(100 * (110 / 105 - 1))
    assert zero["gross_margin"] == 0
    assert missing["gross_margin"] == pytest.approx(70 / 110 * 100) and missing["gross_margin_basis"] == "Yahoo"
    assert research.quality(rows, financial=True)[-1]["gross_margin"] is None
    usd = [dict(period_end="2025-12-31", currency="USD", revenue=110, gross_profit=70)]
    research.china_income("600519", usd)
    assert research.quality(usd)[0]["gross_margin_basis"] == "Yahoo"


@pytest.mark.parametrize("cutoff", ["20250301", "2025-W09-6", ""])
def test_desktop_rejects_ambiguous_cutoffs_before_provider(monkeypatch, cutoff):
    import _desktop_research as research
    import stock_data as provider

    monkeypatch.setattr(provider, "_analyst_consensus", lambda *_a, **_kw: pytest.fail("must validate before fetching"))
    with pytest.raises(ValueError):
        research.expectations("AAPL", cutoff)
    run(dict(view="expectations", symbol="AAPL", cutoff=cutoff), ok=False)
