from tools.backtest import diagnose, diagnose_advanced


def _metrics(**kw):
    base = {
        "total_trades": 10,
        "win_rate": 0.5,
        "profit_loss_ratio": 1.5,
        "max_drawdown": -0.1,
        "total_return": 0.15,
    }
    base.update(kw)
    return base


def _strategy(stop_loss=-0.05, take_profit=0.30):
    return {"exit": {"stop_loss": stop_loss, "take_profit": take_profit}}


class TestTradeCountQuality:
    def test_too_low(self):
        d = diagnose_advanced(_metrics(total_trades=3), [], [], _strategy())
        assert d["trade_count_quality"] == "too_low"

    def test_marginal(self):
        d = diagnose_advanced(_metrics(total_trades=10), [], [], _strategy())
        assert d["trade_count_quality"] == "marginal"

    def test_sufficient(self):
        d = diagnose_advanced(_metrics(total_trades=20), [], [], _strategy())
        assert d["trade_count_quality"] == "sufficient"


class TestFailureReason:
    def test_stop_loss_heavy(self):
        trades = [{"type": "sell", "pnl": -100, "pnl_pct": -0.06, "reason": "stop_loss"}] * 5
        d = diagnose_advanced(_metrics(total_return=-0.1, total_trades=5), trades, [], _strategy(stop_loss=-0.05))
        assert "止损" in d["main_failure_reason"]

    def test_stop_loss_fallback_uses_fraction_pnl(self):
        trades = [{"type": "sell", "pnl": -100, "pnl_pct": -0.06, "reason": ""}] * 5
        d = diagnose_advanced(_metrics(total_return=-0.1, total_trades=5), trades, [], _strategy(stop_loss=-0.05))
        assert d["stop_loss_hit_ratio"] == 1
        assert "止损" in d["main_failure_reason"]
        other_exit = [{"type": "sell", "pnl": -100, "pnl_pct": -0.02, "reason": "exit"}] * 5
        d = diagnose_advanced(_metrics(total_return=-0.1, total_trades=5), other_exit, [], _strategy(stop_loss=-0.05))
        assert d["stop_loss_hit_ratio"] == 0

    def test_low_win_rate(self):
        trades = [{"type": "sell", "pnl": -100, "pnl_pct": -0.03, "reason": "exit"}] * 5
        d = diagnose_advanced(_metrics(total_return=-0.1, win_rate=0.2, total_trades=5), trades, [], _strategy())
        assert "胜率" in d["main_failure_reason"]

    def test_profitable_no_failure(self):
        d = diagnose_advanced(_metrics(total_return=0.2, max_drawdown=-0.1), [], [], _strategy())
        assert d["main_failure_reason"] is None

    def test_high_drawdown_flagged_even_when_profitable(self):
        d = diagnose_advanced(_metrics(total_return=0.2, max_drawdown=-0.3), [], [], _strategy())
        assert d["main_failure_reason"] is not None
        assert "回撤" in d["main_failure_reason"]


class TestRegimeFit:
    def test_early_period_better(self):
        # equity rises then falls
        curve = [
            {"date": "2024-01-01", "equity": 100000},
            {"date": "2024-01-11", "equity": 120000},
            {"date": "2024-01-21", "equity": 110000},
        ]
        d = diagnose_advanced(_metrics(), [], curve, _strategy())
        assert d["regime_fit"] == "better_in_early_period"

    def test_late_period_better(self):
        curve = [
            {"date": "2024-01-01", "equity": 100000},
            {"date": "2024-01-11", "equity": 95000},
            {"date": "2024-01-21", "equity": 115000},
        ]
        d = diagnose_advanced(_metrics(), [], curve, _strategy())
        assert d["regime_fit"] == "better_in_late_period"

    def test_consistent(self):
        curve = [
            {"date": "2024-01-01", "equity": 100000},
            {"date": "2024-01-11", "equity": 108000},
            {"date": "2024-01-21", "equity": 118000},
        ]
        d = diagnose_advanced(_metrics(), [], curve, _strategy())
        assert d["regime_fit"] == "consistent_across_periods"

    def test_short_curve_unknown(self):
        d = diagnose_advanced(_metrics(), [], [], _strategy())
        assert d["regime_fit"] == "unknown"


class TestTrailingStopDiagnostics:
    def test_trailing_stop_reason_counts_as_stop_hit(self):
        # pnl_pct 2.0 defeats the pnl fallback, so only the reason prefix can classify it.
        trades = [{"type": "sell", "pnl": 100, "pnl_pct": 2.0, "reason": "移动止损触发 (较高点回撤 8.0% >= 8.0%)"}] * 5
        d = diagnose_advanced(_metrics(total_return=-0.1, total_trades=5), trades, [], _strategy(stop_loss=-0.05))
        assert d["stop_loss_hit_ratio"] == 1.0
        assert "止损" in d["main_failure_reason"]
        assert not any(s["parameter"] == "exit.stop_loss" for s in d["suggested_parameter_changes"])

    def test_chinese_fixed_stop_reason_counts_as_stop_hit(self):
        # simulate() emits Chinese reasons; the prefix check must recognize them too.
        trades = [{"type": "sell", "pnl": 100, "pnl_pct": 2.0, "reason": "止损触发 (-11.0% <= -10.0%)"}] * 5
        d = diagnose_advanced(_metrics(total_return=-0.1, total_trades=5), trades, [], _strategy(stop_loss=-0.05))
        assert d["stop_loss_hit_ratio"] == 1.0


class TestSuggestedParameterChanges:
    def test_loosen_stop_loss(self):
        trades = [{"type": "sell", "pnl_pct": -0.06, "reason": "stop_loss"}] * 5
        d = diagnose_advanced(_metrics(total_return=-0.1, total_trades=5), trades, [], _strategy(stop_loss=-0.05))
        params = [s["parameter"] for s in d["suggested_parameter_changes"]]
        assert "exit.stop_loss" in params

    def test_raise_take_profit(self):
        # win rate ok, profit/loss ratio too low
        trades = [{"type": "sell", "pnl_pct": 2.0, "reason": "take_profit"}] * 5
        d = diagnose_advanced(
            _metrics(win_rate=0.55, profit_loss_ratio=0.8, total_trades=10),
            trades,
            [],
            _strategy(take_profit=0.10),
        )
        params = [s["parameter"] for s in d["suggested_parameter_changes"]]
        assert "exit.take_profit" in params

    def test_reduce_position_on_drawdown(self):
        d = diagnose_advanced(_metrics(max_drawdown=-0.3), [], [], _strategy())
        params = [s["parameter"] for s in d["suggested_parameter_changes"]]
        assert "position.size" in params


def test_insufficient_exits_do_not_recommend_parameters():
    for trades, status in [
        ([], "无交易"),
        ([{"type": "buy"}], "未平仓"),
        ([{"type": "sell", "reason": "止损触发"}], "样本不足"),
    ]:
        metrics = _metrics(total_return=-0.1, total_trades=sum(t["type"] == "sell" for t in trades))
        d = diagnose_advanced(metrics, trades, [], _strategy())
        assert d["suggested_parameter_changes"] == []
        assert d["main_failure_reason"] is None
        assert status in str(diagnose(metrics, trades))


def test_repeated_rebalances_do_not_diagnose_entry_signals():
    trades = [{"type": "sell", "reason": "定期再平衡 (monthly)", "pnl_pct": -0.2}] * 5
    metrics = _metrics(total_trades=5, total_return=-0.1, win_rate=0)
    result = diagnose_advanced(metrics, trades, [], {"portfolio": {"rebalance": "monthly"}}, allocation=True)
    assert result["main_failure_reason"] is None
    assert result["suggested_parameter_changes"] == []


def test_allocation_evaluation_does_not_recommend_signal_parameters(tmp_path):
    import json

    from tools.backtest import evaluate_result

    path = tmp_path / "allocation.json"
    metrics = _metrics(profit_loss_ratio=0.7, max_drawdown=-0.35, sharpe_ratio=0)
    path.write_text(json.dumps({"mode": "portfolio_allocation", "metrics": metrics}))
    result = evaluate_result(str(path))
    assert result["diagnosis"]["suggestions"] == []
    assert result["diagnosis"]["weaknesses"]


if __name__ == "__main__":
    import os
    import subprocess
    import sys

    r = subprocess.run([sys.executable, "-m", "pytest", __file__, "-q"], cwd=os.path.dirname(os.path.dirname(__file__)))
    sys.exit(r.returncode)
