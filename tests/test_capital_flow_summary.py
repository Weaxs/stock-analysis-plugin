"""Fund-flow split and scoring tests for tools/stock_data.py `capital_flow --mode summary`.

Contract covered here:

- `retail_net_*` is the exact mirror of `main_net_*` (主力+中单+小单 ≡ 0), so it is
  reported as counterparty size, never as an independent signal.
- `fund_flow_score` follows the documented weighting and adjustment formula.
- Partial samples report `insufficient_sample` instead of re-normalising weights.
- `summary` degrades to the efinance daily series when the eastmoney leg fails;
  the old code had no usable fallback (it called the intraday `get_today_bill`).
"""

from argparse import Namespace
from unittest.mock import MagicMock, patch

import pandas as pd
import pytest

from tools.stock_data import _capital_flow_divergence, _capital_flow_score, cmd_capital_flow


def _frame(rows: int, main_pct: float = -4.0, main_net: float = -1e8, trend: str = "down"):
    """Build a canonical capital-flow frame as `cmd_capital_flow` would after renaming."""
    closes = []
    price = 100.0
    for _ in range(rows):
        price *= 0.99 if trend == "down" else 1.01
        closes.append(round(price, 2))
    return pd.DataFrame(
        {
            "main_net_inflow": [main_net] * rows,
            "main_pct": [main_pct] * rows,
            "super_large_net": [main_net / 2] * rows,
            "large_net": [main_net / 2] * rows,
            "medium_net": [-main_net / 3] * rows,
            "small_net": [-2 * main_net / 3] * rows,
            "close": closes,
        }
    )


def _run_summary(monkeypatch, df):
    monkeypatch.setattr("tools.stock_data._akshare_retry", lambda *args, **kwargs: df)
    with patch.dict(__import__("sys").modules, {"akshare": MagicMock()}):
        return cmd_capital_flow(Namespace(symbol="600519", mode="summary"))


class TestMainRetailSplit:
    def test_retail_is_exact_mirror_of_main(self, monkeypatch):
        result = _run_summary(monkeypatch, _frame(25))
        for label in ("5d", "10d", "20d"):
            assert result[f"retail_net_{label}"] == pytest.approx(-result[f"main_net_{label}"])
        assert result["flow_source"] == "eastmoney"

    def test_windows_sum_the_documented_columns(self, monkeypatch):
        result = _run_summary(monkeypatch, _frame(25))
        assert result["main_net_5d"] == pytest.approx(-5e8)
        assert result["main_net_10d"] == pytest.approx(-1e9)
        assert result["main_net_20d"] == pytest.approx(-2e9)


class TestFundFlowScore:
    def test_same_direction_keeps_base_score(self):
        # raw = -4.0 -> base = 50 + 5*(-4) = 30; main and price both down -> no adjustment.
        result = _capital_flow_score(_frame(25, main_pct=-4.0, trend="down"))
        assert result["fund_flow_score"] == 30
        assert result["fund_flow_score_label"] == "偏弱"
        assert result["fund_flow_score_components"]["adjust"] == 0
        assert result["divergence"]["main_vs_price"] == "同向"

    def test_price_up_while_main_sells_is_distribution(self):
        # Price rises while main force sells -> -5, so 30 - 5 = 25.
        result = _capital_flow_score(_frame(25, main_pct=-4.0, trend="up"))
        assert result["fund_flow_score"] == 25
        assert result["divergence"]["main_vs_price"] == "价涨主力卖（派发）"
        assert any("派发" in reason for reason in result["fund_flow_score_components"]["reasons"])

    def test_insufficient_sample_does_not_renormalise(self, monkeypatch):
        result = _run_summary(monkeypatch, _frame(10, main_pct=-4.0))
        assert result["fund_flow_score"] is None
        assert result["fund_flow_score_label"] == "insufficient_sample"
        assert result["main_net_20d"] is None


class TestDivergenceBlock:
    def test_identity_is_stated_explicitly(self):
        block = _capital_flow_divergence(_frame(25), {5: -1e8, 20: -2e8})
        assert "≡ 0" in block["main_minus_retail_identity"]
        assert block["main_vs_retail_20d"]["direction"] == "主力流出/散户接盘"

    def test_short_and_long_split_is_flagged(self):
        block = _capital_flow_divergence(_frame(25), {5: 1e8, 20: -2e8})
        assert block["short_vs_long"] == "short_inflow_in_long_outflow"


class TestSummaryFallback:
    def test_eastmoney_failure_degrades_to_efinance_daily(self):
        rows = _frame(25).to_dict("records")
        with (
            patch("tools.stock_data._akshare_retry", side_effect=Exception("eastmoney down")),
            patch("tools.stock_data._capital_flow_efinance", return_value=rows),
        ):
            result = cmd_capital_flow(Namespace(symbol="600519", mode="summary"))

        # Old code returned the intraday minute rows (a list) or an error here.
        assert isinstance(result, dict)
        assert "error" not in result
        assert result["flow_source"] == "efinance"
        assert result["fund_flow_score"] == 30

    def test_detail_mode_still_caps_at_ten_rows(self):
        rows = _frame(30).to_dict("records")
        with (
            patch("tools.stock_data._akshare_retry", side_effect=Exception("eastmoney down")),
            patch("tools.stock_data._capital_flow_efinance", return_value=rows),
        ):
            result = cmd_capital_flow(Namespace(symbol="600519", mode="detail"))
        assert len(result) == 10
