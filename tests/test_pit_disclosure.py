"""Offline point-in-time selection at the SEC and stock_data provider boundaries."""

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import lixinger
import sec_edgar
import stock_data


def _facts(monkeypatch, **tags):
    gaap = {tag: {"units": {"USD": rows}} for tag, rows in tags.items()}
    monkeypatch.setattr(sec_edgar, "company_facts", lambda symbol: {"facts": {"us-gaap": gaap}})


@pytest.mark.parametrize("annual", [False, True])
def test_comparative_balance_retains_original_period(monkeypatch, annual):
    original = dict(end="2023-12-31", filed="2024-02-01", form="10-K", fp="FY", val=100)
    comparison = dict(original, filed="2024-05-01", form="10-Q", fp="Q1", val=105)
    prior = dict(original, end="2022-12-31", filed="2023-02-01", val=90)
    _facts(monkeypatch, Assets=[comparison, original, prior], Revenues=[dict(original, start="2023-01-01")])
    before = sec_edgar.pit_financials("ABC", "2024-04-01", 2, annual)
    after = sec_edgar.pit_financials("ABC", "2024-06-01", 2, annual)
    assert [row["report_date"] for row in after["periods"]] == ["2023-12-31", "2022-12-31"]
    assert before["periods"][0]["total_assets"] == 100
    assert before["subsequent_revisions"][0]["revised_value"] == 105
    assert after["periods"][0]["total_assets"] == 105


def test_first_disclosure_across_tags_and_late_metrics(monkeypatch):
    first = dict(start="2018-01-01", end="2018-12-31", filed="2019-02-01", form="10-K", fp="FY", val=600)
    later = dict(first, filed="2021-02-01", val=610)
    _facts(
        monkeypatch,
        Revenues=[later],
        RevenueFromContractWithCustomerExcludingAssessedTax=[first],
        GrossProfit=[dict(first, val=120)],
        NetIncomeLoss=[dict(later, val=10)],
        StockholdersEquity=[dict(later, val=100)],
    )
    assert sec_edgar.pit_factor_records("ABC") == [
        {"filed_date": "2019-02-01", "period_end": "2018-12-31", "metrics": {"gross_margin": 0.2}}
    ]
    pit = sec_edgar.pit_financials("ABC", "2020-01-01")
    assert pit["periods"][0]["revenue"] == 600
    assert pit["subsequent_revisions"][0]["revised_value"] == 610


def test_hk_cutoff_precedes_limit(monkeypatch):
    monkeypatch.setenv("LIXINGER_TOKEN", "fixture")
    rows = [
        {
            "date": f"{year}-12-31",
            "reportDate": f"{year + 1}-03-01",
            "reportType": "annual_report",
            "q": {"ps": {"toi": {"t": year}}},
        }
        for year in range(2022, 2025)
    ]
    monkeypatch.setattr(lixinger, "company_data", lambda *args: rows)
    monkeypatch.setattr("_stock_financials.financials_yf", lambda *args: {"market_cap": 123, "currency": "USD"})
    args = SimpleNamespace(symbol="00700.HK", annual=True, periods=1)
    assert stock_data.cmd_financials(args)["periods"][0]["report_date"] == "2024-12-31"
    args.as_of = "2024-05-01"
    result = stock_data.cmd_financials(args)
    assert [r["report_date"] for r in result["periods"]] == ["2023-12-31"]
    assert result["history_units"]["roe"] == "percent"
    assert "market_cap" not in result and result.get("currency") != "USD"
    rows[:] = [rows[1]]
    assert stock_data.cmd_financials(args)["report_date"] == "2023-12-31"


def test_consensus_honors_financial_cutoff(monkeypatch):
    import _consensus

    monkeypatch.setattr("_stock_financials._financials_without_dcf", lambda *args: {"periods": []})
    monkeypatch.setattr(
        _consensus, "consensus", lambda symbol, market, yf, cutoff, tushare: {"requested_as_of": cutoff}
    )
    args = SimpleNamespace(symbol="600519", as_of="2024-05-01", include_consensus=True)
    assert stock_data.cmd_financials(args)["consensus"]["requested_as_of"] == args.as_of
    args.consensus_as_of = "2025-05-01"
    assert "error" in stock_data.cmd_financials(args)


def test_annual_report_preferred_and_revision_reversion_retained(monkeypatch):
    annual = dict(start="2023-01-01", end="2023-12-31", filed="2024-02-01", form="10-K", fp="FY", val=600)
    _facts(
        monkeypatch,
        Revenues=[
            annual,
            dict(annual, start="2023-10-01", val=150),
            dict(annual, filed="2024-04-01", val=580),
            dict(annual, filed="2024-05-01", val=580),
            dict(annual, filed="2024-06-01"),
        ],
    )
    pit = sec_edgar.pit_financials("ABC", "2024-03-01")
    assert [r["revised_value"] for r in pit["subsequent_revisions"]] == [580, 600]
    assert [r["revenue"] for r in pit["periods"]] == [600]


def test_future_annual_flow_cannot_replace_visible_quarter(monkeypatch):
    q = dict(start="2022-10-01", end="2022-12-31", filed="2023-01-05", form="10-K", fp="FY", val=10)
    fy = dict(q, start="2022-01-01", filed="2023-02-05", val=50)
    _facts(monkeypatch, Revenues=[q, fy], Assets=[dict(q, val=100)])
    row = sec_edgar.pit_financials("ABC", "2023-01-10")["periods"][0]
    assert (row["report_type"], row["revenue"], row["total_assets"]) == ("quarterly", 10, 100)
    assert sec_edgar.pit_financials("ABC", "2023-01-10", annual=True)["periods"] == []
    assert sec_edgar.pit_financials("ABC", "2023-02-06")["periods"][0]["revenue"] == 50


def test_no_supported_sec_facts_is_not_a_successful_reconstruction(monkeypatch):
    monkeypatch.setattr(sec_edgar, "company_facts", lambda symbol: {"facts": {"ifrs-full": {}}})
    assert sec_edgar.pit_financials("ABC", "2023-01-10")["pit_status"] == "unsupported_sec_facts"


def test_annual_factor_waits_for_annual_evidence(monkeypatch):
    q = dict(end="2022-12-31", filed="2023-01-05", form="10-Q", fp="Q3", val=10)
    fy = dict(q, start="2022-01-01", filed="2023-02-05", form="10-K", fp="FY", val=50)
    _facts(monkeypatch, Revenues=[fy], Liabilities=[q], StockholdersEquity=[dict(q, val=20)])
    assert sec_edgar.pit_factor_records("ABC") == [
        {"filed_date": "2023-02-05", "period_end": "2022-12-31", "metrics": {"debt_to_equity": 0.5}}
    ]


def test_later_comparative_flow_cannot_delay_annual_balances(monkeypatch):
    balance = dict(end="2022-12-31", filed="2023-02-01", form="10-K", fp="FY", val=10)
    facts = {"Liabilities": [balance], "StockholdersEquity": [dict(balance, val=20)]}
    _facts(monkeypatch, **facts)
    original = sec_edgar.pit_factor_records("ABC")
    assert original == [{"filed_date": "2023-02-01", "period_end": "2022-12-31", "metrics": {"debt_to_equity": 0.5}}]
    _facts(monkeypatch, **facts, Revenues=[dict(balance, start="2022-01-01", filed="2024-02-01", val=50)])
    assert sec_edgar.pit_factor_records("ABC") == original


def test_q4_only_10k_does_not_backfill_late_annual_flows(monkeypatch):
    balance = dict(end="2022-12-31", filed="2023-02-01", form="10-K", fp="FY", val=10)
    q4 = dict(balance, start="2022-10-01")
    fy = dict(balance, start="2022-01-01", filed="2023-03-01", form="10-K/A", val=100)
    facts = dict(
        Liabilities=[balance], StockholdersEquity=[dict(balance, val=20)], Revenues=[q4], GrossProfit=[dict(q4, val=4)]
    )
    _facts(monkeypatch, **facts)
    original = sec_edgar.pit_factor_records("ABC")
    facts["Revenues"].append(fy)
    facts["GrossProfit"].append(dict(fy, val=30))
    _facts(monkeypatch, **facts)
    assert sec_edgar.pit_factor_records("ABC") == original
    assert original == [{"filed_date": "2023-02-01", "period_end": "2022-12-31", "metrics": {"debt_to_equity": 0.5}}]
    assert sec_edgar.pit_financials("ABC", "2023-03-01", annual=True)["periods"][0]["gross_profit"] == 30


def test_annual_repeat_of_quarterly_balances_is_stable_before_later_flow(monkeypatch):
    quarter = dict(end="2022-12-31", filed="2023-01-05", form="10-Q", fp="Q3", val=10)
    annual = dict(quarter, filed="2023-02-01", form="10-K", fp="FY")
    facts = dict(Liabilities=[quarter], StockholdersEquity=[dict(quarter, val=20)])
    _facts(monkeypatch, **facts)
    assert sec_edgar.pit_factor_records("ABC") == []

    facts["Liabilities"].append(annual)
    facts["StockholdersEquity"].append(dict(annual, val=20))
    _facts(monkeypatch, **facts)
    before = sec_edgar.pit_factor_records("ABC")

    flow = dict(annual, start="2022-01-01", filed="2023-03-01", form="10-K/A", val=100)
    _facts(monkeypatch, **facts, Revenues=[flow])
    assert sec_edgar.pit_factor_records("ABC") == before
    assert before == [{"filed_date": "2023-02-01", "period_end": "2022-12-31", "metrics": {"debt_to_equity": 0.5}}]
