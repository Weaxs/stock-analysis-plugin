"""Offline deterministic tests for Roadmap R Batch 1 + Batch 2 (R1, R2, R4, R8, R9, R10, R12, R14)."""

from __future__ import annotations

import json
import math
import sys
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parent.parent
TOOLS_DIR = ROOT / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import sec_edgar  # noqa: E402
import stateless_analysis as sa  # noqa: E402
import stock_data  # noqa: E402

from hermes import tools as hermes_tools  # noqa: E402


def _make_price_series(start: str, closes: list[float]) -> list[dict]:
    d = date.fromisoformat(start)
    out = []
    for c in closes:
        while d.weekday() >= 5:
            d += timedelta(days=1)
        out.append({"date": d.isoformat(), "close": c})
        d += timedelta(days=1)
    return out


# ---------------------------------------------------------------------------
# R10: PEAD / Event Study
# ---------------------------------------------------------------------------


def test_r10_pead_after_close_pre_event_drift_and_buckets():
    # 15 trading days starting 2025-01-02
    stock_closes = [
        100.0,
        101.0,
        102.0,
        105.0,
        108.0,
        118.8,
        120.0,
        121.0,
        120.0,
        119.0,
        118.0,
        117.0,
        110.0,
        109.0,
        108.0,
    ]
    bench_closes = [100.0] * len(stock_closes)
    prices = _make_price_series("2025-01-02", stock_closes)
    bench = _make_price_series("2025-01-02", bench_closes)

    # Day index 4 is prices[4]["date"]; after_close shifts effective_date to prices[5]["date"]
    # Day index 11 is prices[11]["date"]; before_open keeps effective_date = prices[11]["date"]
    payload = {
        "prices": prices,
        "benchmark_prices": bench,
        "price_basis": "qfq",
        "horizons": [-2, 0, 1],
        "event_details": [
            {
                "date": prices[4]["date"],
                "release_session": "after_close",
                "surprise_bucket": "beat",
                "surprise_pct": 12.5,
                "label": "2024Q4",
            },
            {
                "date": prices[12]["date"],
                "release_session": "before_open",
                "surprise_bucket": "miss",
                "surprise_pct": -8.0,
                "label": "2025Q1",
            },
        ],
    }
    res = sa.event_study(payload)
    host = json.loads(hermes_tools.analyze_event_study(payload))
    assert host["pead_summary"] == res["pead_summary"]
    ev0, ev1 = res["events"]
    assert ev0["effective_date"] == prices[5]["date"]
    assert ev0["release_session"] == "after_close"
    assert ev1["effective_date"] == prices[12]["date"]

    # Check pre-event drift (horizon=-2) for ev0: from idx-1-2=2 (102.0) to idx-1=4 (108.0)
    w_pre = next(w for w in ev0["windows"] if w["horizon"] == -2)
    assert w_pre["start_date"] == prices[2]["date"]
    assert w_pre["end_date"] == prices[4]["date"]
    assert math.isclose(w_pre["excess_return_pct"], (108.0 / 102.0 - 1.0) * 100.0, rel_tol=1e-9)

    # Check event day (horizon=0) for ev0: from idx-1=4 (108.0) to idx=5 (118.8) -> +10%
    w_0 = next(w for w in ev0["windows"] if w["horizon"] == 0)
    assert math.isclose(w_0["excess_return_pct"], 10.0, rel_tol=1e-9)

    # Distribution stats and pead_summary buckets
    assert res["summary"]["0"]["samples"] == 2
    assert res["summary"]["0"]["median_excess_return_pct"] is not None
    assert "pead_summary" in res
    assert "-2" in res["pead_summary"]["pre_event_drift"]
    assert "0" in res["pead_summary"]["post_event_drift"]
    assert set(res["pead_summary"]["by_surprise_bucket"].keys()) == {"beat", "miss"}
    assert res["pead_summary"]["by_surprise_bucket"]["beat"]["event_count"] == 1


# ---------------------------------------------------------------------------
# R12: Portfolio Risk Contribution, Rolling & Downside Correlations, Style Exposure
# ---------------------------------------------------------------------------


def test_r12_portfolio_risk_contribution_rolling_downside_and_style():
    prices_a = _make_price_series(
        "2025-01-02",
        [100, 102, 98, 101, 96, 99, 103, 97, 94, 98, 102, 105, 101, 97, 100],
    )
    prices_b = _make_price_series(
        "2025-01-02",
        [50, 51, 48.5, 50.2, 47.0, 49.0, 51.5, 48.0, 46.0, 48.5, 50.5, 52.0, 49.5, 47.0, 49.0],
    )
    payload = {
        "base_currency": "USD",
        "cash": 0,
        "positions": [
            {"symbol": "AAA", "quantity": 10, "price": 100, "currency": "USD", "sector": "Tech", "as_of": "2025-01-22"},
            {
                "symbol": "BBB",
                "quantity": 20,
                "price": 50,
                "currency": "USD",
                "sector": "Health",
                "as_of": "2025-01-22",
            },
        ],
        "histories": [
            {"symbol": "AAA", "prices": prices_a},
            {"symbol": "BBB", "prices": prices_b},
        ],
        "rolling_window": 5,
        "downside_threshold": 0.0,
        "style_exposures": [
            {"symbol": "AAA", "factors": {"size": 1.2, "value": -0.4}},
            {"symbol": "BBB", "factors": {"size": 0.4, "value": 0.8}},
        ],
    }
    res = sa.portfolio(payload)

    rc = res["risk_contribution"]
    half = sa.portfolio({**payload, "cash": 2000, "downside_threshold": -0.05})
    host = json.loads(hermes_tools.analyze_portfolio_risk({**payload, "cash": 2000, "downside_threshold": -0.05}))
    assert host["downside_correlations"] == half["downside_correlations"]
    assert host["risk_contribution"]["portfolio_daily_vol"] == pytest.approx(rc["portfolio_daily_vol"] / 2)
    assert half["risk_contribution"]["portfolio_daily_vol"] == pytest.approx(rc["portfolio_daily_vol"] / 2)
    assert half["downside_correlations"][0]["downside_samples"] == 0
    assert rc["common_dates"] == 15
    assert rc["return_samples"] == 14
    assert math.isclose(rc["covered_weight"], 1.0, rel_tol=1e-9)
    assert rc["portfolio_daily_vol"] > 0
    assert math.isclose(sum(p["risk_contribution_pct"] for p in rc["positions"]), 1.0, rel_tol=1e-9)

    rolling = res["rolling_correlations"]
    assert len(rolling) == 1
    assert rolling[0]["window"] == 5
    assert rolling[0]["rolling_points"] == 10
    assert -1.0 <= rolling[0]["latest"] <= 1.0

    downside = res["downside_correlations"]
    assert len(downside) == 1
    assert downside[0]["basis"] == "portfolio_down_days"
    assert downside[0]["downside_samples"] >= 3
    assert downside[0]["correlation"] is not None

    style = res["style_exposure"]
    assert math.isclose(style["size"]["weighted_exposure"], 0.8, rel_tol=1e-9)
    assert math.isclose(style["value"]["weighted_exposure"], 0.2, rel_tol=1e-9)
    assert style["size"]["missing_symbols"] == []


# ---------------------------------------------------------------------------
# R2: Multi-Period Financial Anomalies & Applicability
# ---------------------------------------------------------------------------


def test_r2_multi_period_financial_anomalies_and_industry_applicability():
    def _m(name, value):
        return {"name": name, "value": value, "unit": "CNY_M", "basis": "annual_consolidated"}

    p2022 = {
        "period": "2022",
        "metrics": [
            _m("revenue", 1000),
            _m("net_income", 100),
            _m("operating_cash_flow", 60),
            _m("total_assets", 1000),
            _m("accounts_receivable", 100),
            _m("inventory", 100),
            _m("rd_expense", 90),
            _m("capitalized_rd", 10),
            _m("non_recurring_items", 10),
        ],
    }
    p2023 = {
        "period": "2023",
        "metrics": [
            _m("revenue", 1100),
            _m("net_income", 120),
            _m("operating_cash_flow", 50),
            _m("total_assets", 1100),
            _m("accounts_receivable", 140),
            _m("inventory", 150),
            _m("rd_expense", 80),
            _m("capitalized_rd", 20),
            _m("non_recurring_items", 50),
        ],
    }
    p2024 = {
        "period": "2024",
        "metrics": [
            _m("revenue", 1200),
            _m("net_income", 130),
            _m("operating_cash_flow", 60),
            _m("total_assets", 1200),
            _m("accounts_receivable", 190),
            _m("inventory", 210),
            _m("rd_expense", 60),
            _m("capitalized_rd", 40),
            _m("non_recurring_items", 60),
        ],
    }
    payload = {
        "previous": {"text": "2023 annual report", "source": "doc:2023", "period": "2023", "metrics": p2023["metrics"]},
        "current": {"text": "2024 annual report", "source": "doc:2024", "period": "2024", "metrics": p2024["metrics"]},
        "financial_quality": True,
        "industry": "manufacturing",
        "periods": [p2022, p2023, p2024],
    }
    res = sa.disclosure(payload)
    fq = res["financial_quality"]
    assert math.isclose(fq["rd_capitalization_ratio"], 0.4, rel_tol=1e-9)
    assert fq["inventory_growth_minus_revenue_pp"] > 15.0
    assert fq["non_recurring_to_net_income"] > 0.3

    mp = fq["multi_period"]
    with pytest.raises(ValueError, match="chronological"):
        sa.disclosure({**payload, "periods": [p2024, p2023]})
    assert mp["applicability"]["scoring_allowed"] is True
    host = json.loads(hermes_tools.analyze_disclosure_changes(payload))
    assert host["financial_quality"]["multi_period"] == mp
    flag_codes = {f["code"] for f in mp["flags"]}
    assert "persistent_low_cash_conversion" in flag_codes
    assert "receivables_outpacing_revenue" in flag_codes
    assert "inventory_outpacing_revenue" in flag_codes
    assert "rising_rd_capitalization" in flag_codes
    assert "high_non_recurring_share" in flag_codes

    parent = dict(p2022, metrics=[dict(m, basis="parent") for m in p2022["metrics"]])
    mixed = sa.disclosure({**payload, "periods": [parent, p2024]})["financial_quality"]["multi_period"]
    assert not {"persistent_low_cash_conversion", "rising_rd_capitalization"} & {f["code"] for f in mixed["flags"]}

    for periods in ([parent, p2023, p2024], [dict(parent, period="2021"), p2023, p2024, dict(parent, period="2025")]):
        host = json.loads(hermes_tools.analyze_disclosure_changes({**payload, "periods": periods}))
        flags = host["financial_quality"]["multi_period"]["flags"]
        trends = [
            (f["code"], f["periods"])
            for f in flags
            if f["code"] in {"persistent_low_cash_conversion", "rising_rd_capitalization"}
        ]
        expected = [
            ("persistent_low_cash_conversion", ["2023", "2024"]),
            ("rising_rd_capitalization", ["2023", "2024"]),
        ]
        if len(periods) == 4:
            expected.append(("persistent_low_cash_conversion", ["2021", "2025"]))
        assert sorted(trends) == sorted(expected)

    # Bank industry exempts industrial working-capital anomaly flags
    bank_res = sa.disclosure({**payload, "industry": "bank"})
    bank_mp = bank_res["financial_quality"]["multi_period"]
    assert bank_mp["applicability"]["scoring_allowed"] is False
    assert all(f["metric"] in bank_mp["applicability"]["applicable_metrics"] for f in bank_mp["flags"])
    bank_flag_codes = {f["code"] for f in bank_mp["flags"]}
    assert "inventory_outpacing_revenue" not in bank_flag_codes
    assert "receivables_outpacing_revenue" not in bank_flag_codes
    assert "high_non_recurring_share" in bank_flag_codes


# ---------------------------------------------------------------------------
# R4: Sum-of-the-Parts (SOTP) Valuation
# ---------------------------------------------------------------------------


def test_r4_sotp_valuation_and_double_counting_guard():
    payload = {
        "mode": "sotp",
        "currency": "USD",
        "units": "USD_M",
        "diluted_shares": 100,
        "cash": 200,
        "debt": 300,
        "corporate_overhead": {"annual_cost": 10, "multiple": 8},
        "conglomerate_discount": 0.1,
        "current_price": 15.0,
        "segments": [
            {"name": "Cloud", "method": "ev_sales", "metric_value": 200, "multiple": 6.0, "ownership_pct": 1.0},
            {"name": "Retail", "method": "ev_ebitda", "metric_value": 100, "multiple": 8.0, "ownership_pct": 0.75},
            {"name": "FinTech", "method": "pe", "metric_value": 20, "multiple": 15.0, "ownership_pct": 1.0},
        ],
    }
    res = sa.dcf(payload)
    assert any("proportionate" in note for note in res["double_counting_audit"]["notes"])
    assert res["mode"] == "sotp"
    # Cloud EV = 1200, Retail attributable EV = 800 * 0.75 = 600 -> EV total = 1800
    assert math.isclose(res["sum_of_ev_segments"], 1800.0, rel_tol=1e-9)
    assert math.isclose(res["segment_implied_minority_deductions"], 200.0, rel_tol=1e-9)
    # FinTech equity = 300
    assert math.isclose(res["sum_of_equity_segments"], 300.0, rel_tol=1e-9)
    # Overhead = 80, net_debt_bridge = 200 - 300 = -100
    # Implied equity = 1800 - 80 - 100 + 300 = 1920; after 10% discount = 1728; per share = 17.28
    assert math.isclose(res["implied_equity_value"], 1920.0, rel_tol=1e-9)
    assert math.isclose(res["post_discount_equity_value"], 1728.0, rel_tol=1e-9)
    assert math.isclose(res["value_per_share"], 17.28, rel_tol=1e-9)

    # Double-counting guard rejects top-level minority_interests when segment ownership_pct < 1
    with pytest.raises(ValueError, match="double-counting"):
        sa.dcf({**payload, "minority_interests": 50})

    # Explicit opt-in succeeds and records audit note
    res_opt = sa.dcf({**payload, "minority_interests": 50, "allow_additional_minority_deduction": True})
    assert res_opt["double_counting_audit"]["notes"]


# ---------------------------------------------------------------------------
# R8: Point-in-Time Financials (SEC EDGAR + A/HK Honest Degradation)
# ---------------------------------------------------------------------------


def test_r8_sec_pit_financials_and_subsequent_revisions():
    fake_facts = {
        "entityName": "Acme Corp",
        "facts": {
            "us-gaap": {
                "Revenues": {
                    "units": {
                        "USD": [
                            {
                                "start": "2023-01-01",
                                "end": "2023-12-31",
                                "val": 1000,
                                "fp": "FY",
                                "form": "10-K",
                                "filed": "2024-02-15",
                                "accn": "0001",
                            },
                            {
                                "start": "2023-01-01",
                                "end": "2023-12-31",
                                "val": 980,
                                "fp": "FY",
                                "form": "10-K/A",
                                "filed": "2024-06-01",
                                "accn": "0002",
                            },
                            {
                                "start": "2024-01-01",
                                "end": "2024-12-31",
                                "val": 1200,
                                "fp": "FY",
                                "form": "10-K",
                                "filed": "2025-02-20",
                                "accn": "0003",
                            },
                        ]
                    }
                },
                "NetIncomeLoss": {
                    "units": {
                        "USD": [
                            {
                                "start": "2023-01-01",
                                "end": "2023-12-31",
                                "val": 100,
                                "fp": "FY",
                                "form": "10-K",
                                "filed": "2024-02-15",
                                "accn": "0001",
                            }
                        ]
                    }
                },
            }
        },
    }
    with patch.object(sec_edgar, "company_facts", return_value=fake_facts):
        pit = sec_edgar.pit_financials("ACME", as_of="2024-03-01", periods=5, annual=True)

    # Only FY2023 is visible as of 2024-03-01; FY2024 (filed 2025-02-20) must not leak
    assert len(pit["periods"]) == 1
    assert pit["periods"][0]["report_date"] == "2023-12-31"
    assert pit["periods"][0]["revenue"] == 1000
    assert pit["periods"][0]["as_of_filed"] == "2024-02-15"
    # Subsequent restatement on 2024-06-01 (1000 -> 980) is captured separately
    assert len(pit["subsequent_revisions"]) == 1
    rev = pit["subsequent_revisions"][0]
    assert rev["metric"] == "revenue"
    assert rev["as_of_value"] == 1000
    assert rev["revised_value"] == 980
    assert rev["delta"] == -20


def test_r8_stock_data_as_of_honest_degradation_for_a_and_hk():
    class Args:
        symbol = "600519"
        periods = 4
        annual = True
        as_of = "2024-05-01"
        consensus_as_of = None
        include_consensus = False
        include_dcf_inputs = False

    fake_a = {"symbol": "600519", "periods": [{"report_date": "2024-12-31", "revenue": 100}], "warnings": []}
    with patch.object(stock_data, "_financials_without_dcf", return_value=fake_a):
        res = stock_data._financials(Args())
    assert res["pit"]["pit_status"] == "restated_only_unavailable"
    assert res["periods"] == []

    # Provider with disclosure_date filters properly
    fake_hk = {
        "symbol": "00700.HK",
        "periods": [
            {"report_date": "2024-12-31", "disclosure_date": "2025-03-20", "revenue": 200},
            {"report_date": "2023-12-31", "disclosure_date": "2024-03-20", "revenue": 180},
        ],
        "warnings": [],
    }
    Args.symbol = "00700.HK"
    with patch.object(stock_data, "_financials_without_dcf", return_value=fake_hk):
        res_hk = stock_data._financials(Args())
    assert res_hk["pit"]["pit_status"] == "disclosure_date_filtered_no_revision_history"
    assert len(res_hk["periods"]) == 1
    assert res_hk["periods"][0]["report_date"] == "2023-12-31"


# ---------------------------------------------------------------------------
# R9: Fundamental Factors, PIT Alignment, Neutralization, Subperiod Comparison
# ---------------------------------------------------------------------------


def test_r9_fundamental_factor_pit_neutralize_and_subperiods():
    # 4 US stocks across 2023 and 2024 (20 trading days total)
    dates_2023 = _make_price_series("2023-12-15", [100.0] * 10)
    dates_2024 = _make_price_series("2024-01-02", [100.0] * 10)
    all_dates = [r["date"] for r in dates_2023 + dates_2024]

    def _bars(step_pct):
        p = 100.0
        out = []
        for d in all_dates:
            out.append({"date": d, "close": round(p, 6)})
            p *= 1.0 + step_pct
        return out

    datasets = [
        {"symbol": "AAA", "price_basis": "adj", "bars": _bars(0.001)},
        {"symbol": "BBB", "price_basis": "adj", "bars": _bars(0.005)},
        {"symbol": "CCC", "price_basis": "adj", "bars": _bars(0.002)},
        {"symbol": "DDD", "price_basis": "adj", "bars": _bars(0.006)},
    ]
    # Fundamental panels: AAA/BBB in Tech, CCC/DDD in Health; higher ROE -> higher return within each sector
    # Include a future filing (2025-01-01) with extreme value that MUST NOT leak into 2023/2024
    panels = [
        {
            "symbol": "AAA",
            "records": [
                {"filed_date": "2023-01-01", "sector": "Tech", "market_cap": 100, "metrics": {"roe": 0.10}},
                {"filed_date": "2025-01-01", "sector": "Tech", "market_cap": 100, "metrics": {"roe": 99.0}},
            ],
        },
        {
            "symbol": "BBB",
            "records": [{"filed_date": "2023-01-01", "sector": "Tech", "market_cap": 120, "metrics": {"roe": 0.30}}],
        },
        {
            "symbol": "CCC",
            "records": [{"filed_date": "2023-01-01", "sector": "Health", "market_cap": 80, "metrics": {"roe": 0.05}}],
        },
        {
            "symbol": "DDD",
            "records": [{"filed_date": "2023-01-01", "sector": "Health", "market_cap": 70, "metrics": {"roe": 0.25}}],
        },
    ]
    payload = {
        "factor": "quality",
        "horizon": 4,
        "groups": 2,
        "datasets": datasets,
        "fundamental_panels": panels,
        "neutralize_by": ["sector", "market_cap"],
        "subperiod_mode": "yearly",
    }
    res = sa.factor(payload)
    assert res["factor"] == "quality"
    assert res["pit_source"] == "caller_pit_panels"
    assert res["metrics_used"] == ["roe"]
    assert res["neutralize_by"] == ["sector", "market_cap"]
    assert res["mean_rank_ic"] is not None and res["mean_rank_ic"] > 0.5
    assert res["mean_spread"] is not None and res["mean_spread"] > 0

    sp = res["subperiod_comparison"]
    assert [row["label"] for row in sp] == ["2023", "2024"]
    assert all(row["periods_count"] >= 1 for row in sp)


# ---------------------------------------------------------------------------
# R1 & R14: Skills + Real Host Boundary Verification
# ---------------------------------------------------------------------------


def test_r1_and_r14_skills_present_and_host_boundary():
    bear_skill = (ROOT / "skills" / "bear-case" / "SKILL.md").read_text(encoding="utf-8")
    assert "name: bear-case" in bear_skill
    assert "证伪" in bear_skill

    thesis_skill = (ROOT / "skills" / "thesis-review" / "SKILL.md").read_text(encoding="utf-8")
    assert "管理层承诺兑现" in thesis_skill

    # Real host boundary call through hermes_tools for SOTP (new optional mode)
    sotp_raw = hermes_tools.calculate_dcf_valuation(
        {
            "mode": "sotp",
            "currency": "USD",
            "units": "USD_M",
            "diluted_shares": 10,
            "segments": [{"name": "Core", "method": "ev_ebitda", "metric_value": 50, "multiple": 10}],
        }
    )
    sotp_data = json.loads(sotp_raw)
    assert sotp_data["mode"] == "sotp"
    assert math.isclose(sotp_data["value_per_share"], 50.0, rel_tol=1e-9)


# ---------------------------------------------------------------------------
# Regression tests for Review Findings (MUST_FIX 1-7 & SHOULD_FIX 1-6)
# ---------------------------------------------------------------------------


def test_r8_asc606_tag_migration_and_pit_factor_records_first_filed():
    # Company reported Revenues in FY2017, then migrated to RevenueFromContractWithCustomerExcludingAssessedTax
    # in FY2018-FY2020, and FY2018 was re-reported comparatively in FY2020's 10-K filed in 2021-02-20.
    fake_facts = {
        "entityName": "Migrator Inc",
        "facts": {
            "us-gaap": {
                "Revenues": {
                    "units": {
                        "USD": [
                            {
                                "start": "2017-01-01",
                                "end": "2017-12-31",
                                "val": 500,
                                "fp": "FY",
                                "form": "10-K",
                                "filed": "2018-02-15",
                                "accn": "0001",
                            }
                        ]
                    }
                },
                "RevenueFromContractWithCustomerExcludingAssessedTax": {
                    "units": {
                        "USD": [
                            {
                                "start": "2018-01-01",
                                "end": "2018-12-31",
                                "val": 600,
                                "fp": "FY",
                                "form": "10-K",
                                "filed": "2019-02-15",
                                "accn": "0002",
                            },
                            {
                                # Comparative re-report of FY2018 inside FY2020 10-K with restated value
                                "start": "2018-01-01",
                                "end": "2018-12-31",
                                "val": 610,
                                "fp": "FY",
                                "form": "10-K",
                                "filed": "2021-02-20",
                                "accn": "0004",
                            },
                            {
                                "start": "2019-01-01",
                                "end": "2019-12-31",
                                "val": 720,
                                "fp": "FY",
                                "form": "10-K",
                                "filed": "2020-02-15",
                                "accn": "0003",
                            },
                        ]
                    }
                },
                "NetIncomeLoss": {
                    "units": {
                        "USD": [
                            {
                                "start": "2018-01-01",
                                "end": "2018-12-31",
                                "val": 60,
                                "fp": "FY",
                                "form": "10-K",
                                "filed": "2019-02-15",
                                "accn": "0002",
                            },
                            {
                                "start": "2019-01-01",
                                "end": "2019-12-31",
                                "val": 90,
                                "fp": "FY",
                                "form": "10-K",
                                "filed": "2020-02-15",
                                "accn": "0003",
                            },
                        ]
                    }
                },
                "StockholdersEquity": {
                    "units": {
                        "USD": [
                            {
                                "end": "2018-12-31",
                                "val": 300,
                                "fp": "FY",
                                "form": "10-K",
                                "filed": "2019-02-15",
                                "accn": "0002",
                            },
                            {
                                "end": "2019-12-31",
                                "val": 360,
                                "fp": "FY",
                                "form": "10-K",
                                "filed": "2020-02-15",
                                "accn": "0003",
                            },
                        ]
                    }
                },
            }
        },
    }
    with patch.object(sec_edgar, "company_facts", return_value=fake_facts):
        pit = sec_edgar.pit_financials("MIGR", as_of="2020-03-01", periods=5, annual=True)
        recs = sec_edgar.pit_factor_records("MIGR")

    # Both FY2019 (new tag) and FY2017 (old tag) must be preserved
    by_end = {p["report_date"]: p for p in pit["periods"]}
    assert by_end["2019-12-31"]["revenue"] == 720
    assert by_end["2018-12-31"]["revenue"] == 600
    assert by_end["2017-12-31"]["revenue"] == 500
    assert any(r["period_end"] == "2018-12-31" and r["revised_value"] == 610 for r in pit["subsequent_revisions"])

    # pit_factor_records must use first_filed (2019-02-15), NOT comparative 2021-02-20
    fy18 = next(r for r in recs if r["period_end"] == "2018-12-31")
    fy19 = next(r for r in recs if r["period_end"] == "2019-12-31")
    assert fy18["filed_date"] == "2019-02-15"
    assert fy19["filed_date"] == "2020-02-15"
    # YoY revenue growth uses original as-filed 600 -> 720 (+20%), not restated 610
    assert math.isclose(fy19["metrics"]["revenue_growth"], 0.20, rel_tol=1e-9)


def test_r8_as_of_strips_top_level_snapshot_and_rejects_dcf_inputs():
    class Args:
        symbol = "600519"
        periods = 1
        annual = False
        as_of = "2024-05-01"
        consensus_as_of = None
        include_consensus = False
        include_dcf_inputs = False

    fake_snapshot = {
        "symbol": "600519",
        "name": "Moutai",
        "source": "akshare",
        "report_date": "2025-12-31",
        "eps": 68.0,
        "revenue": 170000,
        "roe": 30.0,
        "warnings": [],
    }
    with patch.object(stock_data, "_financials_without_dcf", return_value=fake_snapshot):
        res = stock_data._financials(Args())
    assert res["pit"]["pit_status"] == "restated_only_unavailable"
    assert res["periods"] == []
    assert res["report_date"] is None
    # Top-level post-as_of snapshot fields must NOT leak
    assert "eps" not in res and "revenue" not in res and "roe" not in res

    # Combining as_of with include_dcf_inputs returns an explicit error
    Args.include_dcf_inputs = True
    err = stock_data._financials(Args())
    assert "error" in err and "as_of" in err["error"]


def test_r4_sotp_negative_equity_not_improved_by_conglomerate_discount():
    res = sa.dcf(
        {
            "mode": "sotp",
            "currency": "USD",
            "units": "USD_M",
            "diluted_shares": 10,
            "debt": 500,
            "conglomerate_discount": 0.25,
            "segments": [{"name": "Core", "method": "explicit_ev", "value": 400}],
        }
    )
    assert math.isclose(res["implied_equity_value"], -100.0, rel_tol=1e-9)
    assert math.isclose(res["post_discount_equity_value"], -100.0, rel_tol=1e-9)


def test_r2_two_period_anomalies_include_period_zero_and_rd_total_fallback():
    def _m(name, value):
        return {"name": name, "value": value, "unit": "CNY_M", "basis": "annual_consolidated"}

    p1 = {
        "period": "2023",
        "metrics": [
            _m("net_income", 100),
            _m("operating_cash_flow", 50),
            _m("rd_expense", None),
            _m("capitalized_rd", 10),
            _m("rd_total", 100),
        ],
    }
    p2 = {
        "period": "2024",
        "metrics": [
            _m("net_income", 100),
            _m("operating_cash_flow", 40),
            _m("rd_expense", None),
            _m("capitalized_rd", 35),
            _m("rd_total", 100),
        ],
    }
    res = sa.disclosure(
        {
            "previous": {"text": "2023", "source": "doc:1", "period": "2023", "metrics": p1["metrics"]},
            "current": {"text": "2024", "source": "doc:2", "period": "2024", "metrics": p2["metrics"]},
            "financial_quality": True,
            "periods": [p1, p2],
        }
    )
    assert math.isclose(res["financial_quality"]["rd_capitalization_ratio"], 0.35, rel_tol=1e-9)
    flags = {f["code"] for f in res["financial_quality"]["multi_period"]["flags"]}
    assert "persistent_low_cash_conversion" in flags
    assert "rising_rd_capitalization" in flags


def test_r9_neutralize_singleton_sector_and_reject_bool_direction():
    from _research_factors import neutralize_cross_section

    # Singleton sector ("Health") must become None, not 0.0
    out = neutralize_cross_section([1.0, 3.0, 5.0], ["Tech", "Tech", "Health"], [100, 200, 300], ["sector"])
    assert math.isclose(out[0], -1.0, rel_tol=1e-9)
    assert math.isclose(out[1], 1.0, rel_tol=1e-9)
    assert out[2] is None

    # Market cap neutralization requires >= 3 valid stocks
    out_mc = neutralize_cross_section([1.0, 2.0], [None, None], [100, 200], ["market_cap"])
    assert out_mc == [None, None]

    # Boolean direction must be rejected
    with pytest.raises(ValueError, match="direction"):
        sa.factor(
            {
                "factor": "momentum",
                "lookback": 1,
                "horizon": 1,
                "groups": 2,
                "direction": True,
                "datasets": [],
            }
        )


def test_r12_portfolio_validates_params_even_with_single_history_and_underflow_pearson():
    from _research_events_risk import _safe_pearson

    assert _safe_pearson([1e-200, 2e-200, 3e-200], [1.0, 2.0, 3.0]) is None

    with pytest.raises(ValueError, match="rolling_window"):
        sa.portfolio(
            {
                "base_currency": "USD",
                "cash": 0,
                "positions": [{"symbol": "AAA", "quantity": 1, "price": 100, "currency": "USD"}],
                "rolling_window": 1,
            }
        )


def test_r8_optional_as_of_parameter_proof_at_real_host_boundary(tmp_path, monkeypatch):
    """Prove get_financials omits vs forwards --as-of through the real Hermes CLI boundary."""
    stub_script = tmp_path / "stock_data.py"
    stub_script.write_text(
        "import json, sys\nprint(json.dumps({'argv': sys.argv[1:]}))\n",
        encoding="utf-8",
    )
    (tmp_path / "cli_budgets.json").write_text(
        (TOOLS_DIR / "cli_budgets.json").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    monkeypatch.setattr(hermes_tools, "TOOLS_DIR", tmp_path)

    without_as_of = json.loads(hermes_tools.get_financials({"symbol": "AAPL", "annual": True, "periods": 4}))
    assert "--as-of" not in without_as_of["argv"]

    with_as_of = json.loads(
        hermes_tools.get_financials({"symbol": "AAPL", "annual": True, "periods": 4, "as_of": "2024-03-01"})
    )
    assert "--as-of" in with_as_of["argv"]
    idx = with_as_of["argv"].index("--as-of")
    assert with_as_of["argv"][idx + 1] == "2024-03-01"


def test_constant_rolling_and_mismatched_downside_intervals():
    from _research_events_risk import compute_downside_correlations, compute_rolling_correlations

    prices = dict(enumerate([10000000, 13000000, 16900000, 21970000, 28561000, 37129300, 48268090, 62748517]))
    histories = {"A": prices, "B": prices}
    down = compute_downside_correlations(histories, [], benchmark_prices={0: 10, 2: 8})
    assert down[0]["downside_samples"] == 0
    assert compute_rolling_correlations(histories, 7)[0]["rolling_points"] == 0


def test_constant_histories_have_no_risk_to_allocate():
    prices = _make_price_series(
        "2025-01-02", [10000000, 13000000, 16900000, 21970000, 28561000, 37129300, 48268090, 62748517]
    )
    p = {
        "base_currency": "USD",
        "cash": 0,
        "positions": [{"symbol": s, "quantity": 1, "price": 10, "currency": "USD"} for s in ("AAA", "BBB")],
        "histories": [{"symbol": s, "prices": prices} for s in ("AAA", "BBB")],
    }
    assert "risk_contribution" not in sa.portfolio(p)
    p["histories"][1]["prices"] = _make_price_series("2025-01-02", [100, 102, 98, 101, 96, 99, 103, 97])
    risk = sa.portfolio(p)["risk_contribution"]
    assert risk["positions"][0]["standalone_daily_vol"] == 0
    assert risk["positions"][0]["risk_contribution_pct"] == 0
