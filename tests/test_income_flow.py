"""Tests for income statement Sankey flow calculation (tools/_income_flow.py) and CLI contract."""

from __future__ import annotations

import json
import math
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pandas as pd
import pytest

TOOLS_DIR = Path(__file__).resolve().parent.parent / "tools"


class _FakeResp:
    def __init__(self, payload: object, status_code: int = 200):
        self._payload = payload
        self.status_code = status_code
        self.ok = 200 <= status_code < 300

    def raise_for_status(self) -> None:
        if not self.ok:
            raise RuntimeError(f"HTTP {self.status_code}")

    def json(self) -> object:
        return self._payload


def test_build_income_flow_profitable_tech_stock():
    from _income_flow import build_income_flow_period

    cur = {
        "date": "2026-07-31",
        "revenue": 35_082_000_000.0,
        "cost_of_revenue": 8_926_000_000.0,
        "gross_profit": 26_156_000_000.0,
        "rd_expense": 3_390_000_000.0,
        "sga_expense": 897_000_000.0,
        "operating_expense": 4_287_000_000.0,
        "operating_income": 21_869_000_000.0,
        "tax": 2_954_000_000.0,
        "interest": 61_000_000.0,  # 0.17% of revenue -> folded into other_net for exact reconciliation
        "net_income": 19_309_000_000.0,
    }
    prev = {
        "date": "2025-07-31",
        "revenue": 18_120_000_000.0,
        "cost_of_revenue": 4_720_000_000.0,
        "gross_profit": 13_400_000_000.0,
        "rd_expense": 2_294_000_000.0,
        "sga_expense": 684_000_000.0,
        "operating_expense": 2_978_000_000.0,
        "operating_income": 10_417_000_000.0,
        "tax": 1_500_000_000.0,
        "net_income": 9_243_000_000.0,
    }

    row = build_income_flow_period(cur, prev)
    assert row["can_sankey"] is True
    assert row["non_sankey_reason"] is None
    assert row["revenue"] == pytest.approx(35_082_000_000.0)
    assert row["gross_margin"] == pytest.approx(26_156 / 35_082 * 100, rel=1e-3)
    assert row["operating_margin"] == pytest.approx(21_869 / 35_082 * 100, rel=1e-3)
    assert row["net_margin"] == pytest.approx(19_309 / 35_082 * 100, rel=1e-3)
    assert row["revenue_yoy"] == pytest.approx((35_082 - 18_120) / 18_120 * 100, rel=1e-3)
    assert row["cost_yoy"] == pytest.approx((8_926 - 4_720) / 4_720 * 100, rel=1e-3)
    assert row["operating_expense_yoy"] == pytest.approx((4_287 - 2_978) / 2_978 * 100, rel=1e-3)
    assert row["tax_yoy"] == pytest.approx((2_954 - 1_500) / 1_500 * 100, rel=1e-3)
    assert row["net_income_yoy"] == pytest.approx((19_309 - 9_243) / 9_243 * 100, rel=1e-3)

    keys = [item["key"] for item in row["opex_items"]]
    assert "rd" in keys
    assert "sga" in keys
    assert sum(item["amount"] for item in row["opex_items"]) == pytest.approx(4_287_000_000.0)
    assert row["interest"] is None
    assert row["other_net"] == pytest.approx(19_309_000_000.0 + 2_954_000_000.0 - 21_869_000_000.0)
    assert row["other_net_yoy"] is not None


def test_build_income_flow_unitemized_bank_emits_generic_opex_key():
    from _income_flow import build_income_flow_period

    # Bank / un-itemized statement (no rd/sga/sales/admin): must emit key="opex", not "other_opex"
    row = build_income_flow_period(
        {
            "date": "2025-12-31",
            "revenue": 500.0,
            "operating_income": 320.0,
            "tax": 60.0,
            "net_income": 260.0,
        }
    )
    assert row["is_financial_like"] is True
    assert row["can_sankey"] is True
    assert len(row["opex_items"]) == 1
    assert row["opex_items"][0]["key"] == "opex"
    assert row["opex_items"][0]["label"] == "营业费用"
    assert row["opex_items"][0]["amount"] == pytest.approx(180.0)


def test_build_income_flow_a_share_with_segments_and_balancing():
    from _income_flow import build_income_flow_period

    cur = {
        "date": "2025-12-31",
        "label": "2025年报",
        "revenue": 172_000_000_000.0,
        "cost_of_revenue": 15_000_000_000.0,
        "sales_expense": 7_200_000_000.0,
        "admin_expense": 8_300_000_000.0,
        "rd_expense": 190_000_000.0,
        "operate_tax": 27_300_000_000.0,
        "finance_expense": -120_000_000.0,
        "operating_income": 114_800_000_000.0,
        "tax": 29_400_000_000.0,
        "net_income": 85_300_000_000.0,
    }
    segments = [
        {"name": "茅台酒", "amount": 146_500_000_000.0, "pct": 85.17, "yoy": 0.4},
        {"name": "其他系列酒", "amount": 22_300_000_000.0, "pct": 12.97, "yoy": -9.8},
        {"name": "其他(补充)", "amount": 60_000_000.0, "pct": 0.03, "yoy": -77.9},
    ]
    row = build_income_flow_period(
        cur, None, freq="annual", segments=segments, segments_note="按产品分类（2025-12-31）", segments_exact=True
    )
    assert row["can_sankey"] is True
    assert row["segments_exact"] is True
    assert row["gross_profit"] == pytest.approx(157_000_000_000.0)
    opex_keys = {item["key"] for item in row["opex_items"]}
    assert {"operate_tax", "sales", "admin", "rd"}.issubset(opex_keys)
    assert "finance" not in opex_keys
    seg_names = [s["name"] for s in row["segments"]]
    assert "其他(补充)" not in seg_names
    assert "其他业务" in seg_names
    assert sum(s["amount"] for s in row["segments"]) == pytest.approx(172_000_000_000.0)


def test_build_income_flow_preserves_nested_children():
    from _income_flow import build_income_flow_period

    cur = {
        "date": "2026-01-31",
        "revenue": 215_938.0,
        "cost_of_revenue": 62_475.0,
        "gross_profit": 153_463.0,
        "rd_expense": 18_497.0,
        "sga_expense": 4_579.0,
        "operating_income": 130_387.0,
        "tax": 21_383.0,
        "net_income": 120_067.0,
    }
    segments = [
        {
            "name": "Data Center",
            "amount": 193_737.0,
            "yoy": 68.2,
            "children": [
                {"name": "Compute", "amount": 162_361.0, "yoy": 58.9},
                {"name": "Networking", "amount": 31_376.0, "yoy": 141.5},
            ],
        },
        {"name": "Gaming", "amount": 22_201.0, "yoy": 41.3},
    ]
    row = build_income_flow_period(cur, None, freq="annual", segments=segments, segments_exact=True)
    assert row["segments_exact"] is True
    assert row["segments"][0]["name"] == "Data Center"
    assert [c["name"] for c in row["segments"][0]["children"]] == ["Compute", "Networking"]


def test_build_income_flow_loss_and_missing_operating_income_disable_sankey():
    from _income_flow import build_income_flow_period

    loss = build_income_flow_period(
        {
            "date": "2026-06-30",
            "revenue": 1_000_000_000.0,
            "cost_of_revenue": 700_000_000.0,
            "gross_profit": 300_000_000.0,
            "rd_expense": 500_000_000.0,
            "operating_income": -200_000_000.0,
            "tax": 0.0,
            "net_income": -210_000_000.0,
        }
    )
    assert loss["can_sankey"] is False
    assert "亏损" in (loss["non_sankey_reason"] or "")

    bank_missing_op = build_income_flow_period(
        {
            "date": "2025-12-31",
            "revenue": 150_000_000_000.0,
            "tax": 12_000_000_000.0,
            "net_income": 50_000_000_000.0,
        }
    )
    assert bank_missing_op["can_sankey"] is False
    assert "营业利润缺失" in (bank_missing_op["non_sankey_reason"] or "")


def test_build_income_flow_sanitizes_non_finite_values():
    from _income_flow import build_income_flow_period

    cur = {
        "date": "2026-12-31",
        "revenue": 100.0,
        "cost_of_revenue": math.nan,
        "gross_profit": math.inf,
        "operating_income": 30.0,
        "tax": 5.0,
        "net_income": 25.0,
    }
    row = build_income_flow_period(cur, None)
    assert row["cost_of_revenue"] is None
    assert row["gross_profit"] is None
    assert row["is_financial_like"] is True
    assert row["can_sankey"] is True


def test_match_yoy_pairs_quarterly_leap_day_and_52week_year_crossing():
    from _income_flow import pair_yoy_periods

    quarterly = [
        {"date": "2026-07-31", "revenue": 350.0, "net_income": 190.0},
        {"date": "2026-04-30", "revenue": 300.0, "net_income": 160.0},
        {"date": "2025-07-31", "revenue": 180.0, "net_income": 90.0},
    ]
    paired = pair_yoy_periods(quarterly)
    assert paired[0][1]["date"] == "2025-07-31"
    assert paired[1][1] is None

    annual_leap = [
        {"date": "2024-02-29", "revenue": 1000.0},
        {"date": "2023-02-28", "revenue": 800.0},
    ]
    assert pair_yoy_periods(annual_leap)[0][1]["date"] == "2023-02-28"

    crossing = [
        {"date": "2026-01-03", "revenue": 500.0},
        {"date": "2024-12-28", "revenue": 400.0},
    ]
    assert pair_yoy_periods(crossing)[0][1]["date"] == "2024-12-28"


def test_match_a_share_period_segments_respects_taxonomy_and_quarterly_diff():
    from _income_flow import _match_a_share_period_segments

    by_date = {
        "2026-09-30": (
            "2",
            "按产品分类",
            [{"name": "A", "amount": 900.0, "pct": 90.0}, {"name": "B", "amount": 100.0, "pct": 10.0}],
        ),
        "2026-06-30": (
            "2",
            "按产品分类",
            [{"name": "A", "amount": 600.0, "pct": 85.7}, {"name": "B", "amount": 70.0, "pct": 10.0}],
        ),
        "2025-12-31": (
            "2",
            "按产品分类",
            [{"name": "A", "amount": 1200.0, "pct": 80.0}, {"name": "B", "amount": 300.0, "pct": 20.0}],
        ),
        "2024-12-31": (
            "2",
            "按产品分类",
            [{"name": "A", "amount": 1000.0, "pct": 80.0}, {"name": "B", "amount": 250.0, "pct": 20.0}],
        ),
        # Older year fell back to industry ("1") with colliding name "A" -> must NOT cross-compare YoY or mislabel
        "2023-12-31": (
            "1",
            "按行业分类",
            [{"name": "A", "amount": 700.0, "pct": 70.0}, {"name": "C", "amount": 300.0, "pct": 30.0}],
        ),
        # Q2 has industry ("1") while Q1 has product ("2") -> must NOT subtract cross-taxonomy
        "2025-06-30": (
            "1",
            "按行业分类",
            [{"name": "工业", "amount": 600.0, "pct": 60.0}, {"name": "服务", "amount": 400.0, "pct": 40.0}],
        ),
        "2025-03-31": (
            "2",
            "按产品分类",
            [{"name": "A", "amount": 300.0, "pct": 75.0}, {"name": "B", "amount": 100.0, "pct": 25.0}],
        ),
    }
    segs, note, exact = _match_a_share_period_segments("2025-12-31", 1500.0, "annual", by_date)
    assert exact is True
    assert "按产品分类" in (note or "")
    assert {s["name"]: s["yoy"] for s in segs}["A"] == pytest.approx(20.0)

    # 2024-12-31 (type "2") vs 2023-12-31 (type "1") -> YoY must be None (no cross-taxonomy comparison)
    segs_24, _, _ = _match_a_share_period_segments("2024-12-31", 1250.0, "annual", by_date)
    assert {s["name"]: s["yoy"] for s in segs_24}["A"] is None
    # 2023-12-31 keeps its own "按行业分类" label
    _, note_23, exact_23 = _match_a_share_period_segments("2023-12-31", 1000.0, "annual", by_date)
    assert exact_23 is True and "按行业分类" in (note_23 or "")

    # Cross-taxonomy Q2 (type "1") - Q1 (type "2") must NOT fabricate standalone quarter
    q2_segs, _, q2_exact = _match_a_share_period_segments("2025-06-30", 600.0, "quarterly", by_date)
    assert q2_exact is False and q2_segs == []

    # Same-taxonomy Q3 (2026-09-30 minus 2026-06-30) succeeds cleanly
    q3_segs, q3_note, q3_exact = _match_a_share_period_segments("2026-09-30", 330.0, "quarterly", by_date)
    assert q3_exact is True
    assert "单季还原" in (q3_note or "")
    assert {s["name"]: s["amount"] for s in q3_segs} == {"A": pytest.approx(300.0), "B": pytest.approx(30.0)}

    # Renamed secondary segment between cumulative dates must abort differencing (never fabricate 3x Q3)
    renamed = {
        "2026-06-30": (
            "2",
            "按产品分类",
            [{"name": "Core", "amount": 950.0, "pct": 95.0}, {"name": "OldSeg", "amount": 50.0, "pct": 5.0}],
        ),
        "2026-09-30": (
            "2",
            "按产品分类",
            [{"name": "Core", "amount": 1425.0, "pct": 95.0}, {"name": "NewSeg", "amount": 75.0, "pct": 5.0}],
        ),
    }
    ren_segs, _, ren_exact = _match_a_share_period_segments("2026-09-30", 500.0, "quarterly", renamed)
    assert ren_exact is False and ren_segs == []


def test_fetch_a_share_segments_skips_eastmoney_sub_breakdown_rows(monkeypatch):
    import _income_flow

    # EastMoney includes flat "其中:" sub-rows alongside parent segments (e.g. SZ000333) -> must exclude to avoid double-counting
    monkeypatch.setattr(
        _income_flow,
        "http_get",
        lambda *a, **kw: _FakeResp(
            {
                "zygcfx": [
                    {
                        "REPORT_DATE": "2025-12-31 00:00:00",
                        "MAINOP_TYPE": "2",
                        "ITEM_NAME": "智能家居业务",
                        "MAIN_BUSINESS_INCOME": 657.0,
                        "MBI_RATIO": 0.657,
                    },
                    {
                        "REPORT_DATE": "2025-12-31 00:00:00",
                        "MAINOP_TYPE": "2",
                        "ITEM_NAME": "商业及工业解决方案",
                        "MAIN_BUSINESS_INCOME": 269.0,
                        "MBI_RATIO": 0.269,
                    },
                    {
                        "REPORT_DATE": "2025-12-31 00:00:00",
                        "MAINOP_TYPE": "2",
                        "ITEM_NAME": "其中:工业技术",
                        "MAIN_BUSINESS_INCOME": 150.0,
                        "MBI_RATIO": 0.150,
                    },
                    {
                        "REPORT_DATE": "2025-12-31 00:00:00",
                        "MAINOP_TYPE": "2",
                        "ITEM_NAME": "其中：楼宇科技",
                        "MAIN_BUSINESS_INCOME": 119.0,
                        "MBI_RATIO": 0.119,
                    },
                    {
                        "REPORT_DATE": "2025-12-31 00:00:00",
                        "MAINOP_TYPE": "2",
                        "ITEM_NAME": "其他(补充)",
                        "MAIN_BUSINESS_INCOME": 74.0,
                        "MBI_RATIO": 0.074,
                    },
                ]
            }
        ),
    )
    by_date, failed = _income_flow._fetch_a_share_segments_history("SZ000333")
    assert failed is False
    _, _, items = by_date["2025-12-31"]
    names = [x["name"] for x in items]
    assert not any(n.startswith(("其中:", "其中：")) for n in names)
    assert sum(x["amount"] for x in items) == pytest.approx(1000.0)


def test_devalue_and_extract_sa_period_items():
    from _income_flow import _devalue, _extract_sa_period_items

    arr = [
        {"data": 1},
        {"trailing": 2},
        [3],
        {"name": 4, "values": 5},
        "Data Center Revenue",
        [6],
        {"x": 7, "y": 8, "growth": 9},
        "2026-01-25",
        193_737.0,
        68.19,
    ]
    decoded = _devalue(arr)
    items = _extract_sa_period_items(decoded["data"]["trailing"], "2026-01-31")
    assert len(items) == 1
    assert items[0]["name"] == "Data Center"
    assert items[0]["amount"] == pytest.approx(193_737.0)
    assert items[0]["yoy"] == pytest.approx(68.19)


def test_fetch_a_share_errors_and_segment_failure_skip_cache(tmp_path, monkeypatch):
    import _cache
    import _income_flow

    monkeypatch.setattr(_cache, "CACHE_DIR", tmp_path)

    # 1. Empty lrbAjaxNew raises and does not cache
    def fake_empty_lrb(url, params=None, **kwargs):
        if "lrbDateAjaxNew" in url:
            return _FakeResp({"data": [{"REPORT_DATE": "2025-12-31 00:00:00"}]})
        if "lrbAjaxNew" in url:
            return _FakeResp({"data": []})
        return _FakeResp({"zygcfx": []})

    monkeypatch.setattr(_income_flow, "http_get", fake_empty_lrb)
    with pytest.raises(ValueError, match="未返回"):
        _income_flow.get_income_flow("sh600519", freq="annual", periods=4)
    assert list(tmp_path.glob("*.json")) == []

    # 2. Non-dict EastMoney JSON masks cleanly into ValueError (never leaks raw AttributeError)
    monkeypatch.setattr(_income_flow, "http_get", lambda *a, **kw: _FakeResp(None))
    with pytest.raises(ValueError, match="暂不可用"):
        _income_flow.get_income_flow("sh600519", freq="annual", periods=4)

    # 3. BusinessAnalysis HTTP 500 -> returns income statement + warning and skips 24h cache
    def fake_seg_fail(url, params=None, **kwargs):
        if "lrbDateAjaxNew" in url:
            return _FakeResp({"data": [{"REPORT_DATE": "2025-12-31 00:00:00"}]})
        if "lrbAjaxNew" in url:
            return _FakeResp(
                {
                    "data": [
                        {
                            "REPORT_DATE": "2025-12-31 00:00:00",
                            "REPORT_DATE_NAME": "2025年报",
                            "TOTAL_OPERATE_INCOME": 1000.0,
                            "OPERATE_COST": 400.0,
                            "OPERATE_PROFIT": 300.0,
                            "INCOME_TAX": 50.0,
                            "NETPROFIT": 250.0,
                        }
                    ]
                }
            )
        return _FakeResp({}, status_code=500)

    monkeypatch.setattr(_income_flow, "http_get", fake_seg_fail)
    res = _income_flow.get_income_flow("600519", freq="annual", periods=2)
    assert len(res["periods"]) == 1
    assert any("主营构成" in w for w in res["warnings"])
    assert list(tmp_path.glob("*.json")) == []


def test_fetch_yf_currency_strict_and_masks_json_decode_error(tmp_path, monkeypatch):
    import _cache
    import _income_flow

    monkeypatch.setattr(_cache, "CACHE_DIR", tmp_path)

    # 1. JSONDecodeError (a ValueError subclass) from yfinance must be masked cleanly
    class _BrokenTicker:
        @property
        def income_stmt(self):
            raise json.JSONDecodeError("raw html <html>secret</html>", "<html>", 0)

    monkeypatch.setattr("yfinance.Ticker", lambda sym: _BrokenTicker())
    with pytest.raises(ValueError) as exc_info:
        _income_flow.get_income_flow("NVDA", freq="annual", periods=2)
    assert "暂不可用" in str(exc_info.value)
    assert "<html>" not in str(exc_info.value)

    # 2. financialCurrency missing -> never substitute trading currency HKD, and trailing all-NaN stub column is skipped
    stmt = pd.DataFrame(
        {
            pd.Timestamp("2026-06-30"): {
                "Total Revenue": math.nan,
                "Net Income": math.nan,
                "Tax Rate For Calcs": 0.15,
            },
            pd.Timestamp("2025-12-31"): {
                "Total Revenue": 1000.0,
                "Cost Of Revenue": 400.0,
                "Gross Profit": 600.0,
                "Research And Development": 100.0,
                "Operating Income": 500.0,
                "Tax Provision": 100.0,
                "Net Income": 400.0,
            },
        }
    )

    class _FakeTicker:
        income_stmt = stmt
        quarterly_income_stmt = stmt

    monkeypatch.setattr("yfinance.Ticker", lambda sym: _FakeTicker())
    monkeypatch.setattr("_stock_financials._yf_info", lambda sym, ticker=None: {"currency": "HKD"})
    res = _income_flow.get_income_flow("00700.HK", freq="annual", periods=2)
    assert res["currency"] is None
    assert len(res["periods"]) == 1 and res["periods"][0]["date"] == "2025-12-31"
    assert any("币种" in w for w in res["warnings"])

    # 3. All-stub statement raises ValueError and never caches an empty 200 payload
    stub_only = pd.DataFrame({pd.Timestamp("2025-12-31"): {"Tax Rate For Calcs": 0.2}})

    class _StubTicker:
        income_stmt = stub_only
        quarterly_income_stmt = stub_only

    monkeypatch.setattr("yfinance.Ticker", lambda sym: _StubTicker())
    with pytest.raises(ValueError, match="有效利润表"):
        _income_flow.get_income_flow("SPY", freq="annual", periods=2)
    assert list(tmp_path.glob("*.json")) == []


def test_non_exact_segments_do_not_divide_by_quarterly_revenue_and_dedupe_other():
    from _income_flow import _compress_segments, build_income_flow_period

    # Cumulative 12-month reference segments attached to a single quarter must NOT compute pct = 800 / 250 = 320%
    row = build_income_flow_period(
        {
            "date": "2026-09-30",
            "revenue": 250.0,
            "cost_of_revenue": 100.0,
            "operating_income": 100.0,
            "tax": 20.0,
            "net_income": 80.0,
        },
        freq="quarterly",
        segments=[
            {"name": "主业A", "amount": 800.0, "pct": None},
            {"name": "主业B", "amount": 200.0, "pct": 20.0},
        ],
        segments_note="按产品分类（累计，仅供参考）",
        segments_exact=False,
    )
    by_name = {s["name"]: s for s in row["segments"]}
    assert by_name["主业A"]["pct"] is None
    assert by_name["主业B"]["pct"] == pytest.approx(20.0)

    # Compressing >6 segments when "其他业务" is already in the top slice merges into a single "其他业务"
    many = [
        {"name": "业务1", "amount": 500.0, "pct": 50.0},
        {"name": "其他业务", "amount": 200.0, "pct": 20.0},
        {"name": "业务2", "amount": 100.0, "pct": 10.0},
        {"name": "业务3", "amount": 80.0, "pct": 8.0},
        {"name": "业务4", "amount": 60.0, "pct": 6.0},
        {"name": "业务5", "amount": 40.0, "pct": 4.0},
        {"name": "业务6", "amount": 20.0, "pct": None},
    ]
    compressed = _compress_segments(many, max_items=6)
    others = [s for s in compressed if s["name"] == "其他业务"]
    assert len(others) == 1
    assert others[0]["amount"] == pytest.approx(220.0)
    assert others[0]["pct"] is None

    # US stock with an existing "Other" segment and a >0.8% revenue gap merges into "Other" (no duplicate "其他业务")
    us_row = build_income_flow_period(
        {
            "date": "2026-01-31",
            "revenue": 1000.0,
            "cost_of_revenue": 400.0,
            "operating_income": 400.0,
            "tax": 80.0,
            "net_income": 320.0,
        },
        freq="annual",
        segments=[
            {"name": "Core", "amount": 850.0},
            {"name": "Other", "amount": 100.0},
        ],
        segments_exact=True,
    )
    assert [s["name"] for s in us_row["segments"]] == ["Core", "Other"]
    assert us_row["segments"][1]["amount"] == pytest.approx(150.0)


def test_fetch_yf_us_segments_selection_currency_guard_and_malformed_fallback(tmp_path, monkeypatch):
    import _cache
    import _income_flow

    monkeypatch.setattr(_cache, "CACHE_DIR", tmp_path)

    stmt = pd.DataFrame(
        {
            pd.Timestamp("2026-01-31"): {
                "Total Revenue": 215_938.0,
                "Cost Of Revenue": 62_475.0,
                "Gross Profit": 153_463.0,
                "Research And Development": 18_497.0,
                "Selling General And Administration": 4_579.0,
                "Operating Income": 130_387.0,
                "Tax Provision": 21_383.0,
                "Net Income": 120_067.0,
            }
        }
    )

    class _FakeTicker:
        income_stmt = stmt
        quarterly_income_stmt = stmt

    monkeypatch.setattr("yfinance.Ticker", lambda sym: _FakeTicker())

    def encode_sa(payload: dict) -> dict:
        # Minimal SvelteKit devalue envelope where nodes[-1].data = [{"data": 1}, payload]
        # (non-int values pass through _devalue verbatim)
        return {"nodes": [{"type": "data", "data": [{"data": 1}, payload]}]}

    # (a) USD annual picks finer-grained market-platform breakdown and attaches Data Center sub-segments
    def fake_sa_ok(url, **kwargs):
        if "revenue-by-segment" in url:
            return _FakeResp(
                encode_sa(
                    {
                        "navigationItems": ["Revenue by Market Platform", "Data Center Revenue Breakdown"],
                        "data": {
                            "trailing": [
                                {"name": "Compute & Networking", "values": [{"x": "2026-01-25", "y": 195_000.0}]},
                                {"name": "Graphics", "values": [{"x": "2026-01-25", "y": 20_938.0}]},
                            ]
                        },
                    }
                )
            )
        if "revenue-by-market-platform" in url:
            return _FakeResp(
                encode_sa(
                    {
                        "data": {
                            "trailing": [
                                {
                                    "name": "Data Center Revenue",
                                    "values": [{"x": "2026-01-25", "y": 193_737.0, "growth": 68.2}],
                                },
                                {
                                    "name": "Gaming Revenue",
                                    "values": [{"x": "2026-01-25", "y": 16_042.0, "growth": 41.3}],
                                },
                                {
                                    "name": "Other Revenue",
                                    "values": [{"x": "2026-01-25", "y": 6_159.0, "growth": 50.0}],
                                },
                            ]
                        }
                    }
                )
            )
        if "data-center-revenue-breakdown" in url:
            return _FakeResp(
                encode_sa(
                    {
                        "data": {
                            "trailing": [
                                {"name": "Compute", "values": [{"x": "2026-01-25", "y": 162_361.0, "growth": 58.9}]},
                                {"name": "Networking", "values": [{"x": "2026-01-25", "y": 31_376.0, "growth": 141.5}]},
                            ]
                        }
                    }
                )
            )
        return _FakeResp({}, status_code=404)

    monkeypatch.setattr(_income_flow, "http_get", fake_sa_ok)
    monkeypatch.setattr("_stock_financials._yf_info", lambda sym, ticker=None: {"financialCurrency": "USD"})
    nvda = _income_flow.get_income_flow("NVDA", freq="annual", periods=2)
    p0 = nvda["periods"][0]
    assert p0["segments_exact"] is True
    assert [s["name"] for s in p0["segments"]] == ["Data Center", "Gaming", "Other"]
    assert [c["name"] for c in p0["segments"][0]["children"]] == ["Compute", "Networking"]

    # (b) Non-USD reporter (e.g. CNY ADR) skips StockAnalysis completely
    sa_calls = {"n": 0}

    def fail_if_called(url, **kwargs):
        sa_calls["n"] += 1
        raise AssertionError(f"StockAnalysis must not be called for non-USD currency: {url}")

    monkeypatch.setattr(_income_flow, "http_get", fail_if_called)
    monkeypatch.setattr("_stock_financials._yf_info", lambda sym, ticker=None: {"financialCurrency": "CNY"})
    baba = _income_flow.get_income_flow("BABA", freq="annual", periods=2)
    assert sa_calls["n"] == 0
    assert baba["currency"] == "CNY"
    assert baba["periods"][0]["segments"] == []

    # (c) Malformed StockAnalysis inner schema degrades cleanly without failing valid Yahoo statement
    monkeypatch.setattr(
        _income_flow,
        "http_get",
        lambda url, **kw: _FakeResp(
            encode_sa({"navigationItems": "bad-not-a-list", "data": ["bad-list-instead-of-dict"]})
        ),
    )
    monkeypatch.setattr("_stock_financials._yf_info", lambda sym, ticker=None: {"financialCurrency": "USD"})
    degraded = _income_flow.get_income_flow("MSFT", freq="annual", periods=2)
    assert degraded["currency"] == "USD"
    assert degraded["periods"][0]["revenue"] == pytest.approx(215_938.0)
    assert degraded["periods"][0]["segments"] == []


def test_get_income_flow_routes_prefixed_a_share_and_rejects_index(tmp_path, monkeypatch):
    import _cache
    import _income_flow

    monkeypatch.setattr(_cache, "CACHE_DIR", tmp_path)

    with pytest.raises(ValueError, match="指数"):
        _income_flow.get_income_flow("sh000001")
    with pytest.raises(ValueError, match="指数"):
        _income_flow.get_income_flow("^GSPC")
    with pytest.raises(ValueError, match="ETF"):
        _income_flow.get_income_flow("510300")

    # Invalid A-share code with EastMoney status=-1 stops immediately on first attempt (no 4x round-trips)
    date_calls = {"n": 0}

    def fake_invalid_code(url, **kwargs):
        date_calls["n"] += 1
        return _FakeResp({"status": -1, "message": "股票代码不合法", "data": []})

    monkeypatch.setattr(_income_flow, "http_get", fake_invalid_code)
    with pytest.raises(ValueError, match="未查到"):
        _income_flow.get_income_flow("999999", freq="annual")
    assert date_calls["n"] == 1

    seen: list[str] = []

    def fake_a(sym: str, *, freq: str, periods: int):
        seen.append(sym)
        return {"symbol": sym, "freq": freq, "currency": "CNY", "source": "东方财富", "warnings": [], "periods": []}

    monkeypatch.setattr(_income_flow, "_fetch_a_share_income_flow", fake_a)
    _income_flow.get_income_flow("bj920001", freq="annual")
    _income_flow.get_income_flow("sh600519", freq="annual")
    assert seen == ["920001", "600519"]


def test_stock_data_income_flow_cli_exit_codes_and_json():
    fail = subprocess.run(
        [sys.executable, str(TOOLS_DIR / "stock_data.py"), "income_flow", "sh000001"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert fail.returncode != 0
    err_payload = json.loads(fail.stdout)
    assert "error" in err_payload and "指数" in err_payload["error"]

    import io
    from contextlib import redirect_stdout

    import stock_data as sd

    fake_res = {
        "symbol": "NVDA",
        "freq": "annual",
        "currency": "USD",
        "source": "yfinance",
        "warnings": [],
        "periods": [{"date": "2026-01-31", "revenue": 100.0, "bad_nan": math.nan}],
    }
    with patch("_income_flow.get_income_flow", return_value=fake_res):
        args = sd._build_parser().parse_args(["income_flow", "NVDA", "--freq", "annual"])
        res = sd.cmd_income_flow(args)
    assert res["symbol"] == "NVDA"
    buf = io.StringIO()
    with redirect_stdout(buf):
        sd.output(res)
    parsed = json.loads(buf.getvalue())
    assert parsed["periods"][0]["bad_nan"] is None


def test_unbalanced_operating_credit_and_non_operating_gain_use_fallback():
    import _income_flow

    # Negative finance expense creates an operating credit (gross 60 < op 50 + sales 20) -> fallback
    op_credit = _income_flow.build_income_flow_period(
        {
            "date": "2025-12-31",
            "revenue": 100.0,
            "cost_of_revenue": 40.0,
            "sales_expense": 20.0,
            "finance_expense": -10.0,
            "operating_income": 50.0,
            "tax": 10.0,
            "net_income": 40.0,
        },
        freq="annual",
    )
    assert op_credit["can_sankey"] is False
    assert "营业内净收益" in (op_credit["non_sankey_reason"] or "")

    # Balanced control (finance_expense=0, operating_income=40) stays Sankey-ready
    balanced = _income_flow.build_income_flow_period(
        {
            "date": "2025-12-31",
            "revenue": 100.0,
            "cost_of_revenue": 40.0,
            "sales_expense": 20.0,
            "finance_expense": 0.0,
            "operating_income": 40.0,
            "tax": 10.0,
            "net_income": 30.0,
        },
        freq="annual",
    )
    assert balanced["can_sankey"] is True

    # Non-operating gain exceeding net income (op 10, other_net 50, tax 20, net 40) -> fallback
    non_op_heavy = _income_flow.build_income_flow_period(
        {
            "date": "2025-12-31",
            "revenue": 100.0,
            "cost_of_revenue": 50.0,
            "rd_expense": 40.0,
            "operating_income": 10.0,
            "tax": 20.0,
            "net_income": 40.0,
        },
        freq="annual",
    )
    assert non_op_heavy["other_net"] == pytest.approx(50.0)
    assert non_op_heavy["can_sankey"] is False
    assert "非经营性收益" in (non_op_heavy["non_sankey_reason"] or "")


def test_subtract_cum_segments_rejects_negative_quarterly_delta():
    import _income_flow

    prev_items = [
        {"name": "A", "amount": 600.0, "pct": 60.0},
        {"name": "B", "amount": 300.0, "pct": 30.0},
        {"name": "C", "amount": 100.0, "pct": 10.0},
    ]
    shrunk_cur = [
        {"name": "A", "amount": 800.0, "pct": None},
        {"name": "B", "amount": 400.0, "pct": None},
        {"name": "C", "amount": 90.0, "pct": None},
    ]
    assert _income_flow._subtract_cum_segments(shrunk_cur, prev_items, ref_rev=290.0) is None

    by_date = {
        "2025-06-30": ("2", "按产品分类", prev_items),
        "2025-09-30": ("2", "按产品分类", shrunk_cur),
    }
    segs, _, exact = _income_flow._match_a_share_period_segments("2025-09-30", 290.0, "quarterly", by_date)
    assert exact is False
    assert segs == []

    # Control: positive C delta (+10) still succeeds with exact quarterly segments totaling 310
    grown_cur = [
        {"name": "A", "amount": 800.0, "pct": None},
        {"name": "B", "amount": 400.0, "pct": None},
        {"name": "C", "amount": 110.0, "pct": None},
    ]
    diffs = _income_flow._subtract_cum_segments(grown_cur, prev_items, ref_rev=310.0)
    assert diffs is not None
    assert sum(d["amount"] for d in diffs) == pytest.approx(310.0)
