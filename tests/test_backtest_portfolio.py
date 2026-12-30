"""Tests for multi-asset portfolio, DCA, and periodic rebalance backtesting."""

import json
import sys

import numpy as np
import pandas as pd
import pytest

from tools import backtest


def _make_df(dates, prices, volume=1_000_000, opens=None, limit_up=None, limit_down=None, currency=None):
    data = {
        "date": pd.to_datetime(dates),
        "open": opens if opens is not None else prices,
        "high": [p * 1.02 for p in prices] if limit_up is None and limit_down is None else prices,
        "low": [p * 0.98 for p in prices] if limit_up is None and limit_down is None else prices,
        "close": prices,
        "volume": volume if isinstance(volume, list) else [volume] * len(dates),
        "adjusted": ["qfq"] * len(dates),
    }
    if limit_up is not None:
        data["limit_up"] = limit_up
    if limit_down is not None:
        data["limit_down"] = limit_down
    if currency is not None:
        data["currency"] = [currency] * len(dates)
    return pd.DataFrame(data)


def test_monthly_rebalance_sells_winner_and_buys_laggard():
    dates = pd.bdate_range("2025-01-02", periods=65)
    a_prices = np.linspace(10.0, 20.0, 65)
    b_prices = np.full(65, 10.0)
    datasets = {"510300": _make_df(dates, a_prices), "510500": _make_df(dates, b_prices)}
    strategy = {
        "name": "Equal Rebalance",
        "portfolio": {"rebalance": "monthly", "weighting": "equal"},
        "simulation": {"execution": "next_open", "slippage": 0.0, "commission": 0.0, "stamp_tax": 0.0},
    }
    res = backtest.simulate_portfolio(datasets, strategy, capital=100_000, start="2025-01-03")
    assert res["mode"] == "portfolio_allocation"
    assert res["final_equity"] > 100_000
    sells = [t for t in res["trades"] if t["type"] == "sell"]
    assert any(t["symbol"] == "510300" and "再平衡" in t["reason"] for t in sells)
    assert len(res["final_holdings"]) == 2
    weights = {h["symbol"]: h["weight"] for h in res["final_holdings"]}
    assert 0.4 <= weights["510300"] <= 0.6


@pytest.mark.parametrize("other", ["qfq", "total_return", None])
def test_portfolio_reports_price_bases_without_changing_returns(other, tmp_path, monkeypatch, capsys):
    dates = pd.bdate_range("2026-08-03", periods=40)
    frame = _make_df(dates, np.full(40, 10.0))
    second = frame.assign(adjusted=other) if other else frame.drop(columns="adjusted")
    frames = {"AAPL": frame, "MSFT": second}
    monkeypatch.setattr("_price_data.run_tool", lambda _, argv, **kw: frames[argv[1]].to_dict("records"))
    path = tmp_path / "equal.yaml"
    path.write_text("portfolio: {weighting: equal}\nsimulation: {slippage: 0, commission: 0}\n")
    monkeypatch.setattr(
        sys, "argv", ["backtest.py", "run", str(path), "AAPL,MSFT", "--start", "2026-08-03", "--end", "2026-09-25"]
    )
    backtest.main()
    result = json.loads(capsys.readouterr().out)
    expected = other or "unspecified_provider_basis"
    assert result["price_basis_by_symbol"] == {"AAPL": "qfq", "MSFT": expected}
    assert result["metrics"]["total_return"] == 0
    if other == "qfq":
        assert not result["warnings"]
    else:
        assert any("AAPL=qfq" in w and f"MSFT={expected}" in w for w in result["warnings"])


def test_run_portfolio_discloses_truncated_data_and_stale_final_mark(tmp_path, monkeypatch, capsys):
    dates = pd.bdate_range("2026-08-03", periods=60)
    # Pre-start bars may be fetched for warmup and must not inflate coverage.
    frames = {
        "AAPL": _make_df(dates[:31], [10.0] * 31),
        "MSFT": _make_df(dates.delete(15), [10.0] * 59),
    }
    monkeypatch.setattr("_price_data.run_tool", lambda _script, argv, **_: frames[argv[1]].to_dict("records"))
    strategy = tmp_path / "allocation.yaml"
    strategy.write_text("portfolio: {weighting: equal}\nsimulation: {slippage: 0, commission: 0}\n", encoding="utf-8")
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "backtest.py",
            "run",
            str(strategy),
            "AAPL,MSFT",
            "--start",
            "2026-08-04",
            "--end",
            "2026-10-23",
            "--capital",
            "10000",
        ],
    )

    backtest.main()
    result = json.loads(capsys.readouterr().out)

    assert result["period"] == "2026-08-04 to 2026-10-23"
    assert result["data_coverage"] == {
        "AAPL": {"start": "2026-08-04", "end": "2026-09-14", "bars": 30},
        "MSFT": {"start": "2026-08-04", "end": "2026-10-23", "bars": 58},
    }
    assert any("1 missing session" in warning and "MSFT" in warning for warning in result["warnings"])
    assert any("AAPL" in warning and "coverage" in warning for warning in result["warnings"])
    assert any("AAPL" in warning and "2026-09-14" in warning and "stale" in warning for warning in result["warnings"])
    holdings = {row["symbol"]: row for row in result["final_holdings"]}
    assert holdings["AAPL"]["price_date"] == "2026-09-14"
    assert holdings["MSFT"]["price_date"] == "2026-10-23"
    assert result["final_capital"] == 10_000


def test_flat_price_dca_has_zero_drawdown_zero_sharpe_and_zero_twr(tmp_path, monkeypatch):
    dates = pd.bdate_range("2025-01-02", periods=65)
    df = _make_df(dates, np.full(65, 10.0))
    monkeypatch.setattr(backtest, "fetch_kline", lambda sym, *a, **kw: df)
    strat = tmp_path / "flat_dca.yaml"
    strat.write_text(
        "name: FlatDCA\ndca:\n  frequency: monthly\n  amount: 10000\nsimulation:\n  execution: next_open\n  slippage: 0\n  commission: 0\n  stamp_tax: 0\n",
        encoding="utf-8",
    )
    res = backtest.run_backtest(str(strat), "AAPL", "2025-01-02", "2025-04-02", 10_000)
    assert res["contributions"]["count"] >= 2
    assert res["metrics"]["time_weighted_return"] == 0.0
    assert res["metrics"]["max_drawdown"] == 0.0
    assert res["metrics"]["sharpe_ratio"] == 0.0
    assert res["metrics"]["annual_return"] == 0.0


def test_twr_links_overnight_jump_before_open_contribution():
    # Close day0=128, day1 opens at 256 (100% overnight gain), $128 DCA deposited at open -> TWR must be 100%, not 50%
    dates = pd.to_datetime(["2025-01-31", "2025-02-03", "2025-02-04"])
    df = pd.DataFrame(
        {
            "date": dates,
            "open": [128.0, 256.0, 256.0],
            "high": [128.0, 256.0, 256.0],
            "low": [128.0, 256.0, 256.0],
            "close": [128.0, 256.0, 256.0],
            "volume": [1000, 1000, 1000],
            "adjusted": ["qfq"] * 3,
        }
    )
    strategy = {
        "dca": {"frequency": "monthly", "amount": 128},
        "simulation": {"execution": "next_open", "slippage": 0.0, "commission": 0.0, "stamp_tax": 0.0},
    }
    res = backtest.simulate_portfolio({"AAPL": df}, strategy, capital=128, start="2025-01-31")
    assert res["time_weighted_return"] == 1.0


def test_biweekly_schedule_is_continuous_across_year_boundary():
    b1 = backtest._schedule_bucket(pd.Timestamp("2025-12-22"), "biweekly")
    b2 = backtest._schedule_bucket(pd.Timestamp("2025-12-29"), "biweekly")
    b3 = backtest._schedule_bucket(pd.Timestamp("2026-01-05"), "biweekly")
    assert b1 == b2
    assert b3 == b2 + 1


def test_dca_deploys_when_drift_threshold_skips_rebalance():
    dates = pd.bdate_range("2025-01-02", periods=65)
    df = _make_df(dates, np.full(65, 10.0))
    strategy = {
        "portfolio": {"rebalance": "monthly", "weighting": "equal", "drift_threshold": 0.2},
        "dca": {"frequency": "monthly", "amount": 100},
        "simulation": {"execution": "next_open", "slippage": 0.0, "commission": 0.0, "stamp_tax": 0.0},
    }
    res = backtest.simulate_portfolio({"AAPL": df}, strategy, capital=1_000, start="2025-01-03")
    assert res["contributions"]["count"] >= 2
    assert res["final_cash"] == 0.0
    assert any("定期定投" in t["reason"] for t in res["trades"])


def test_stop_loss_does_not_reenter_on_same_bar_and_persists_when_blocked():
    # Stop triggers on day 1 close (10 -> 7), day 2 has 0 volume (blocked), day 2 close recovers to 10, day 3 trades -> must still sell and not reenter same bar
    dates = pd.to_datetime(["2025-01-02", "2025-01-03", "2025-01-06", "2025-01-07", "2025-01-08"])
    df = pd.DataFrame(
        {
            "date": dates,
            "open": [10.0, 10.0, 7.0, 10.0, 10.0],
            "high": [10.0, 10.0, 10.0, 10.0, 10.0],
            "low": [10.0, 7.0, 7.0, 10.0, 10.0],
            "close": [10.0, 7.0, 10.0, 10.0, 10.0],
            "volume": [1000, 1000, 0, 1000, 1000],
            "adjusted": ["qfq"] * 5,
        }
    )
    strategy = {
        "entry": {"conditions": [{"indicator": "close", "operator": ">", "value": 5}], "logic": "all"},
        "exit": {"conditions": [], "stop_loss": -0.05, "take_profit": 0.5},
        "position": {"max_positions": 1, "size": 0.5},
        "simulation": {"execution": "next_open", "slippage": 0.0, "commission": 0.0, "stamp_tax": 0.0},
    }
    res = backtest.simulate_portfolio({"AAPL": df}, strategy, capital=10_000, start="2025-01-03")
    # Day 1 buys using 50% size (5000 = 500 shares), day 2 stop blocked, day 3 sells and does NOT re-buy on day 3!
    buys_d3 = [t for t in res["trades"] if t["type"] == "buy" and t["date"] == "2025-01-07"]
    sells_d3 = [t for t in res["trades"] if t["type"] == "sell" and t["date"] == "2025-01-07"]
    assert len(sells_d3) == 1
    assert buys_d3 == []
    assert res["trades"][0]["shares"] == 500  # position.size=0.5 applied
    assert res["execution"]["blocked_orders"] == 1
    assert res["execution"]["unfilled_order"] is False


def test_staggered_start_date_retries_initial_allocation():
    d_a = pd.bdate_range("2025-01-02", periods=10)
    d_b = pd.bdate_range("2025-01-06", periods=8)
    datasets = {"AAPL": _make_df(d_a, np.full(10, 10.0)), "MSFT": _make_df(d_b, np.full(8, 10.0))}
    strategy = {
        "portfolio": {"rebalance": "none", "weighting": "equal"},
        "simulation": {"execution": "next_open", "slippage": 0.0, "commission": 0.0, "stamp_tax": 0.0},
    }
    res = backtest.simulate_portfolio(datasets, strategy, capital=10_000, start="2025-01-03")
    held = {h["symbol"]: h["shares"] for h in res["final_holdings"]}
    assert held == {"AAPL": 500, "MSFT": 500}
    assert res["final_cash"] == 0.0


def test_numeric_yaml_weight_keys_and_signal_rebalance_conflict_and_defaults():
    dates = pd.bdate_range("2025-01-02", periods=10)
    datasets = {"510300": _make_df(dates, np.full(10, 10.0)), "510500": _make_df(dates, np.full(10, 10.0))}
    # Numeric int key 510300 resolved cleanly
    strategy = {
        "portfolio": {"rebalance": "none", "weighting": "custom", "weights": {510300: 0.6, "510500": 0.4}},
        "simulation": {"execution": "next_open", "slippage": 0.0, "commission": 0.0, "stamp_tax": 0.0},
    }
    res = backtest.simulate_portfolio(datasets, strategy, capital=100_000, start="2025-01-03")
    weights = {h["symbol"]: h["weight"] for h in res["final_holdings"]}
    assert weights["510300"] == 0.6 and weights["510500"] == 0.4

    # Rebalance + entry.conditions conflict rejected
    with pytest.raises(ValueError, match="rebalance"):
        backtest.simulate_portfolio(
            datasets,
            {
                "entry": {"conditions": [{"indicator": "close", "operator": ">", "value": 1}]},
                "portfolio": {"rebalance": "monthly"},
            },
            capital=100_000,
        )

    # Single-symbol signal + DCA preserves default -10% stop_loss
    drop_df = _make_df(dates, [10, 10, 8, 8, 8, 8, 8, 8, 8, 8])
    sig_dca = {
        "entry": {"conditions": [{"indicator": "close", "operator": ">", "value": 9}]},
        "dca": {"frequency": "monthly", "amount": 1000},
        "simulation": {"execution": "next_open", "slippage": 0.0, "commission": 0.0, "stamp_tax": 0.0},
    }
    res_stop = backtest.simulate_portfolio({"AAPL": drop_df}, sig_dca, capital=10_000, start="2025-01-03")
    assert any(t["type"] == "sell" and "止损" in t["reason"] for t in res_stop["trades"])


def test_price_limit_up_blocks_portfolio_buy():
    dates = pd.bdate_range("2025-01-02", periods=5)
    df = _make_df(dates, [10.0, 11.0, 11.0, 11.0, 11.0], limit_up=[11.0, 11.0, 12.1, 12.1, 12.1])
    strategy = {
        "portfolio": {"rebalance": "none", "weighting": "equal"},
        "simulation": {"execution": "next_open", "slippage": 0.0, "commission": 0.0, "stamp_tax": 0.0},
    }
    res = backtest.simulate_portfolio({"600519": df}, strategy, capital=100_000, start="2025-01-03")
    assert res["execution"]["blocked_orders"] == 1
    assert res["trades"][0]["date"] == "2025-01-06"


def test_duplicate_canonical_symbols_and_mixed_hk_counters_rejected():
    dates = pd.bdate_range("2025-01-02", periods=40)
    with pytest.raises(ValueError, match="Duplicate instrument"):
        backtest.simulate_portfolio(
            {"600519": _make_df(dates, np.full(40, 100.0)), "sh600519": _make_df(dates, np.full(40, 100.0))},
            {"portfolio": {"rebalance": "monthly"}},
            capital=100_000,
        )
    with pytest.raises(ValueError, match="quote currency"):
        backtest.simulate_portfolio(
            {"2807.HK": _make_df(dates, np.full(40, 10.0)), "9807.HK": _make_df(dates, np.full(40, 10.0))},
            {"portfolio": {"rebalance": "monthly"}},
            capital=100_000,
        )
    with pytest.raises(ValueError, match="single market"):
        backtest.simulate_portfolio(
            {"600519": _make_df(dates, np.full(40, 100.0)), "AAPL": _make_df(dates, np.full(40, 100.0))},
            {"portfolio": {"rebalance": "monthly"}},
            capital=100_000,
        )
    # 9988.HK (Alibaba) and 9618.HK (JD) are HKD main-board equities, not USD ETF counters
    ok_hk = backtest.simulate_portfolio(
        {"00700.HK": _make_df(dates, np.full(40, 300.0)), "9988.HK": _make_df(dates, np.full(40, 80.0))},
        {"portfolio": {"rebalance": "monthly"}},
        capital=100_000,
    )
    assert ok_hk["currency"] == "HKD"


def test_allocation_mode_enforces_explicit_exits_without_reentry():
    dates = pd.bdate_range("2025-01-02", periods=50)
    # Symbol A drops -20% on day 4; Symbol B stays flat
    prices_a = [10.0, 10.0, 10.0, 8.0] + [8.0] * 46
    prices_b = [10.0] * 50
    datasets = {"AAA": _make_df(dates, prices_a), "BBB": _make_df(dates, prices_b)}
    strategy = {
        "portfolio": {"rebalance": "monthly", "weighting": "equal"},
        "dca": {"frequency": "monthly", "amount": 2_000},
        "exit": {"stop_loss": -0.10},
        "simulation": {"execution": "next_open", "slippage": 0.0, "commission": 0.0, "stamp_tax": 0.0},
    }
    res = backtest.simulate_portfolio(datasets, strategy, capital=10_000, start="2025-01-03")
    a_trades = [t for t in res["trades"] if t["symbol"] == "AAA"]
    assert len(a_trades) == 2
    assert a_trades[0]["type"] == "buy"
    assert a_trades[1]["type"] == "sell" and "止损" in a_trades[1]["reason"]
    assert all(h["symbol"] != "AAA" for h in res["final_holdings"])


def test_blocked_dca_contribution_retries_on_next_tradable_bar():
    dates = pd.bdate_range("2025-01-02", periods=30)
    # 2025-02-03 is the first business day of February (index 22) -> block trading via volume=0 on that bar only
    feb_idx = next(i for i, d in enumerate(dates) if d.month == 2)
    df = _make_df(dates, np.full(len(dates), 10.0))
    df.loc[feb_idx, "volume"] = 0
    strategy = {
        "portfolio": {"rebalance": "none", "weighting": "equal"},
        "dca": {"frequency": "monthly", "amount": 5_000},
        "simulation": {"execution": "next_open", "slippage": 0.0, "commission": 0.0, "stamp_tax": 0.0},
    }
    res = backtest.simulate_portfolio({"AAPL": df}, strategy, capital=10_000, start="2025-01-03")
    assert res["execution"]["blocked_orders"] == 1
    assert res["execution"]["unfilled_order"] is False
    # Initial 1000 shares + retried 500 shares deployed on next tradable bar (and never doubled)
    assert res["final_holdings"][0]["shares"] == 1500
    assert res["final_cash"] == 0.0
    dca_buys = [t for t in res["trades"] if t["type"] == "buy" and "定期定投" in t["reason"]]
    assert len(dca_buys) == 1 and dca_buys[0]["date"] == str(dates[feb_idx + 1].date())


def test_rebalance_plus_dca_retains_blocked_symbol_budget_until_tradable():
    dates = pd.bdate_range("2025-01-02", periods=30)
    feb_idx = next(i for i, d in enumerate(dates) if d.month == 2)
    df = _make_df(dates, np.full(len(dates), 10.0))
    df.loc[feb_idx, "volume"] = 0
    strategy = {
        "portfolio": {"rebalance": "monthly", "weighting": "equal"},
        "dca": {"frequency": "monthly", "amount": 100},
        "simulation": {"execution": "next_open", "slippage": 0.0, "commission": 0.0, "stamp_tax": 0.0},
    }
    res = backtest.simulate_portfolio({"AAPL": df}, strategy, capital=1_000, start="2025-01-03")
    assert res["execution"]["blocked_orders"] == 1
    assert res["execution"]["unfilled_order"] is False
    # Jan 100 shares + Feb 10 shares deployed on next tradable bar after rebalance bar was suspended
    assert res["final_holdings"][0]["shares"] == 110
    assert res["final_cash"] == 0.0

    # If the suspended bar is the final bar, unfilled_order stays True
    df_end = df.iloc[: feb_idx + 1].copy()
    res_end = backtest.simulate_portfolio({"AAPL": df_end}, strategy, capital=1_000, start="2025-01-03")
    assert res_end["execution"]["unfilled_order"] is True
    assert res_end["final_cash"] == 100.0


def test_rebalance_clears_overweight_missing_bar_dca_and_reserves_cash_for_suspended_underweight():
    dates = pd.bdate_range("2025-01-02", periods=30)
    feb_idx = next(i for i, d in enumerate(dates) if d.month == 2)

    # Case 1: Overweight symbol (rises to 30 before rebalance) with missing bar on rebalance date must NOT keep DCA budget
    aapl_prices = [10.0] * (feb_idx - 1) + [30.0] * (len(dates) - feb_idx + 1)
    msft_prices = [10.0] * len(dates)
    df_aapl_missing = _make_df(dates, aapl_prices).drop(index=feb_idx).reset_index(drop=True)
    df_msft = _make_df(dates, msft_prices)
    res_ow = backtest.simulate_portfolio(
        {"AAPL": df_aapl_missing, "MSFT": df_msft},
        {
            "portfolio": {"rebalance": "monthly", "weighting": "custom", "weights": {"AAPL": 0.25, "MSFT": 0.25}},
            "dca": {"frequency": "monthly", "amount": 200},
            "simulation": {"execution": "next_open", "slippage": 0.0, "commission": 0.0, "stamp_tax": 0.0},
        },
        capital=1_000,
        start="2025-01-03",
    )
    aapl_buys = [t for t in res_ow["trades"] if t["symbol"] == "AAPL" and t["type"] == "buy"]
    assert len(aapl_buys) == 1, "overweight missing-bar symbol must not DCA-buy on next bar"

    # Case 2: 3 equal-weight symbols (AAPL, MSFT, NVDA), monthly rebalance + monthly DCA 99.
    # NVDA surges (overweight) and is suspended alongside underweight MSFT on rebalance day.
    # AAPL must leave MSFT's $33 DCA cash reserved so MSFT executes on resume (and unfilled_order becomes False).
    df_aapl = _make_df(dates, [10.0] * len(dates))
    df_msft2 = _make_df(dates, [10.0] * len(dates))
    df_nvda = _make_df(dates, [10.0] * feb_idx + [20.0] * (len(dates) - feb_idx))
    df_msft2.loc[feb_idx, "volume"] = 0
    df_nvda.loc[feb_idx, "volume"] = 0
    res_3 = backtest.simulate_portfolio(
        {"AAPL": df_aapl, "MSFT": df_msft2, "NVDA": df_nvda},
        {
            "portfolio": {"rebalance": "monthly", "weighting": "equal"},
            "dca": {"frequency": "monthly", "amount": 99},
            "simulation": {"execution": "next_open", "slippage": 0.0, "commission": 0.0, "stamp_tax": 0.0},
        },
        capital=300,
        start="2025-01-03",
    )
    msft_feb_buys = [
        t for t in res_3["trades"] if t["symbol"] == "MSFT" and t["date"] == str(dates[feb_idx + 1].date())
    ]
    assert len(msft_feb_buys) == 1 and msft_feb_buys[0]["shares"] >= 3
    assert res_3["execution"]["unfilled_order"] is False

    # Case 3: MSFT is underweight & suspended on feb_idx (price=10), then resumes at price=100 (> $33 budget) -> unfilled_order stays True
    df_msft_expensive = _make_df(dates, [10.0] * (feb_idx + 1) + [100.0] * (len(dates) - feb_idx - 1))
    df_msft_expensive.loc[feb_idx, "volume"] = 0
    res_unfilled = backtest.simulate_portfolio(
        {"AAPL": df_aapl, "MSFT": df_msft_expensive, "NVDA": df_nvda},
        {
            "portfolio": {"rebalance": "monthly", "weighting": "equal"},
            "dca": {"frequency": "monthly", "amount": 99},
            "simulation": {"execution": "next_open", "slippage": 0.0, "commission": 0.0, "stamp_tax": 0.0},
        },
        capital=300,
        start="2025-01-03",
    )
    assert res_unfilled["execution"]["unfilled_order"] is True


@pytest.mark.parametrize(
    "weights, expected",
    [({"AAPL": 1, "MSFT": 0}, {"AAPL": 5000}), ({"AAPL": 0.6, "MSFT": 0.2}, {"AAPL": 3000, "MSFT": 1000})],
)
def test_signal_custom_weights_scale_entry_equity(weights, expected):
    dates = pd.bdate_range("2025-01-02", periods=3)
    df = _make_df(dates, [10] * 3)
    strategy = {
        "entry": {"conditions": [{"indicator": "close", "operator": ">", "value": 5}]},
        "position": {"size": 0.5},
        "portfolio": {"weighting": "custom", "weights": weights},
        "simulation": {"slippage": 0, "commission": 0},
    }
    result = backtest.simulate_portfolio({"MSFT": df, "AAPL": df}, strategy, 10000)
    assert {t["symbol"]: t["amount"] for t in result["trades"]} == expected
    assert result["final_cash"] == 10000 - sum(expected.values())


@pytest.mark.parametrize("price, volume, blocked", [(10, 0, 1), (20000, 1000, 0)])
def test_signal_slot_remains_open_after_failed_buy(price, volume, blocked):
    dates = pd.bdate_range("2025-01-02", periods=3)
    frames = {
        "AAPL": _make_df(dates, [price] * 3, volume=volume),
        "MSFT": _make_df(dates, [10] * 3),
        "META": _make_df(dates, [10] * 3),
    }
    strategy = {
        "entry": {"conditions": [{"indicator": "close", "operator": ">", "value": 5}]},
        "position": {"max_positions": 1, "size": 0.5},
    }
    result = backtest.simulate_portfolio(frames, strategy, 10000)
    assert [t["symbol"] for t in result["trades"]] == ["MSFT"]
    assert result["execution"]["blocked_orders"] == blocked


@pytest.mark.parametrize("execution", ["next_open", "same_close"])
def test_portfolio_warns_only_for_unavailable_entry_history(tmp_path, monkeypatch, capsys, execution):
    dates = pd.bdate_range("2024-01-02", periods=340)
    frames = {"AAPL": _make_df(dates, [10] * 340), "MSFT": _make_df(dates[-40:], [10] * 40)}
    monkeypatch.setattr(backtest, "fetch_kline", lambda sym, *args: frames[sym])
    path = tmp_path / "momentum.yaml"
    path.write_text(
        "entry:\n  conditions: [{indicator: monthly_momentum, period: 252, operator: '>', value: 0}]\n"
        f"simulation: {{execution: {execution}}}\n",
        encoding="utf-8",
    )
    start = str(dates[-40].date())
    monkeypatch.setattr(
        sys, "argv", ["backtest.py", "run", str(path), "AAPL,MSFT", "--start", start, "--end", str(dates[-1].date())]
    )
    assert backtest.main() is None
    result = json.loads(capsys.readouterr().out)
    (warning,) = result["warnings"]
    assert "MSFT" in warning and "Entry indicator is unavailable: monthly_momentum(252)" in warning
    assert start in warning


def test_later_signal_sizes_from_current_equity_including_existing_holdings():
    dates = pd.bdate_range("2025-01-02", periods=3)
    frames = {"AAPL": _make_df(dates, [10, 10, 12]), "MSFT": _make_df(dates, [4, 10, 10])}
    strategy = {
        "entry": {"conditions": [{"indicator": "close", "operator": ">", "value": 5}]},
        "portfolio": {"weighting": "custom", "weights": {"AAPL": 0.5, "MSFT": 0.25}},
        "simulation": {"slippage": 0, "commission": 0},
    }
    result = backtest.simulate_portfolio(frames, strategy, 10000)
    # The second entry uses 25% of 5000 cash plus 500 shares at the new open of 12.
    assert [(t["symbol"], t["amount"]) for t in result["trades"]] == [("AAPL", 5000), ("MSFT", 2750)]


def test_losing_rebalance_is_not_a_stop(monkeypatch):
    dates = pd.bdate_range("2025-01-02", periods=38)
    monkeypatch.setattr(
        backtest, "load_strategy", lambda _: {"portfolio": {"rebalance": "monthly", "weighting": "equal"}}
    )
    monkeypatch.setattr(
        backtest,
        "fetch_kline",
        lambda s, *args: _make_df(dates, np.linspace(10, 7 if s == "510300" else 4, len(dates))),
    )
    result = backtest.run_backtest("", "510300,510500", "2025-01-03", "2025-02-21", 100000)
    (sell,) = [t for t in result["trades"] if t["type"] == "sell"]
    assert sell["reason"].startswith("定期再平衡") and sell["pnl_pct"] < -0.10
    assert result["diagnostics"]["stop_loss_hit_ratio"] == 0


def test_class_share_aliases_rejected_before_fetch(monkeypatch):
    monkeypatch.setattr(backtest, "load_strategy", lambda _: {})
    monkeypatch.setattr(backtest, "fetch_kline", lambda *_: pytest.fail("duplicate fetched"))
    result = backtest.run_backtest("", "BRK.B,BRK-B", None, None, 10000)
    assert "Duplicate instrument" in result["error"]
