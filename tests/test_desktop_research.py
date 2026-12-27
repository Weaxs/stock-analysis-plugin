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
    monkeypatch.setattr(stock_data, "_yf_info", lambda *_: {"financialCurrency": "USD", "sector": "Technology"})
    row = stock_data._yf_dcf_inputs("AAPL", 5)["periods"][0]
    assert row["revenue"] == 100 and row["revenue_basis"] == "Operating Revenue"
    assert row["inventory"] == 20 and row["net_income"] == 12 and row["accounts_receivable"] == 10
    assert row["capital_expenditure"] == 4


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
    monkeypatch.setattr(stock_data, "_yf_info", lambda *_: {"financialCurrency": "USD", "sector": "Financial Services"})
    row = stock_data._yf_dcf_inputs("JPM", 5)["periods"][0]
    assert row["revenue"] is None
    assert row["debt_incomplete"] is True
