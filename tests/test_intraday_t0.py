import json
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

CLI = Path(__file__).resolve().parents[1] / "tools" / "intraday_t0.py"


def session():
    start = datetime.fromisoformat("2026-11-30T09:30:00+08:00")
    bars = []

    def add(o, h, low, c, volume):
        end = start + timedelta(minutes=len(bars) + 1)
        bars.append(dict(timestamp=end.isoformat(), open=o, high=h, low=low, close=c, volume=volume))

    for _ in range(20):
        add(10.02, 10.12, 10.00, 10.05, 1000)
    add(10.05, 10.05, 9.99, 10.00, 800)
    add(10.00, 10.16, 10.00, 10.14, 1500)
    add(10.14, 10.20, 10.12, 10.18, 1500)
    add(10.18, 10.23, 10.15, 10.20, 1500)
    return {
        "bars": bars,
        "period": "1m",
        "support": {"price": 10, "basis": "platform", "as_of": start.isoformat()},
    }


def test_cli_empty_and_invalid_inputs():
    for bars, expected in [([], 0), ([{}], 1)]:
        proc = subprocess.run(
            [sys.executable, str(CLI), "analyze"],
            input=json.dumps({"bars": bars}),
            capture_output=True,
            text=True,
        )
        assert proc.returncode == expected
        result = json.loads(proc.stdout)
        if expected:
            assert result["error"]
        else:
            assert result["support_level"] == "unavailable"


def test_confirmation_uses_two_subsequent_closed_bars_and_no_tick_proxy():
    from tools import intraday_t0

    data = session()
    for count in (22, 23):
        result = intraday_t0.analyze({**data, "bars": data["bars"][:count]})
        assert result["state"] == "Trigger"
        assert result["metrics"]["hold_vwap"] is None
    result = intraday_t0.analyze(data)
    assert result["state"] == "Acceptance"
    assert result["support_level"] == "strong"
    assert result["metrics"]["hold_vwap"] is True
    assert result["metrics"]["aggression_ratio"] is None
    assert result["evidence_basis"] == "price_volume_proxy"
    assert result["quantity"] is None


def ready_session():
    data = session()
    context = [{"timestamp": bar["timestamp"], "close": 100} for bar in data["bars"]]
    data.update(
        benchmark_bars=context,
        sector_bars=list(context),
        target_price=10.75,
        price_limits={"lower": 9, "upper": 11},
        order={
            "base_shares": 1000,
            "sellable_shares": 350,
            "cash": 4000,
            "lot_size": 100,
            "buy_fee_bps": 3,
            "sell_fee_bps": 8,
            "minimum_fee": 5,
            "slippage_bps": 5,
        },
    )
    return data


def extend(data, price, volume=1000):
    end = datetime.fromisoformat(data["bars"][-1]["timestamp"]) + timedelta(minutes=1)
    data["bars"].append(dict(timestamp=end.isoformat(), open=price, high=price, low=price, close=price, volume=volume))
    for key in ("benchmark_bars", "sector_bars"):
        data[key].append(dict(timestamp=end.isoformat(), close=100))


def test_backtest_fills_next_bar_and_pairs_only_sellable_base():
    from tools import intraday_t0

    data = ready_session()
    for close in (10.22, 10.75, 10.78):
        extend(data, close)
    result = intraday_t0.backtest(
        {
            "sessions": [
                {
                    **data,
                    "price_limits": {"lower": 9, "upper": 11},
                    "regime": "sideways",
                }
            ],
            "order": data["order"],
            "out_of_sample_from": "2026-11-30",
        }
    )
    trade = result["trades"][0]
    assert trade["entry"]["bar_end"] == data["bars"][24]["timestamp"]
    assert trade["exit"]["bar_end"] == data["bars"][26]["timestamp"]
    assert trade["buy_shares"] == trade["sell_shares"] == 300
    assert trade["net_pnl"] < (10.78 - 10.22) * 300
    assert result["samples"]["out_of_sample"]["metrics"]["total_trades"] == 1
    assert result["samples"]["out_of_sample"]["validation_status"] == "unverified"


def test_warmup_zero_denominators_and_missing_bar_are_unavailable():
    from tools import intraday_t0

    data = session()
    data["bars"] = [{**bar, "open": 10, "high": 10, "low": 10, "close": 10, "volume": 0} for bar in data["bars"]]
    result = intraday_t0.analyze(data)
    assert result["support_level"] == "unavailable"
    assert result["metrics"]["close_position"] is None
    assert result["metrics"]["recovery"] is None
    assert result["metrics"]["vwap"] is None
    assert result["metrics"]["sell_volume_ratio"] is None
    data["bars"].pop(2)
    result = intraday_t0.analyze(data)
    assert result["data_complete_through_as_of"] is False
    assert result["support_level"] == "unavailable"


def test_fake_reclaim_and_atr_break_invalidate_without_rearming():
    from tools import intraday_t0

    data = ready_session()
    data["bars"][-2].update(open=10.04, high=10.04, low=10.01, close=10.02)
    result = intraday_t0.analyze(data)
    assert result["state"] == "Failure"
    assert result["metrics"]["hold_vwap"] is False
    assert result["invalidation"]["reason"] == "vwap_lost_during_confirmation"
    assert result["acceptance"] is None

    data = ready_session()
    data["bars"][20]["low"] = 9.80
    result = intraday_t0.analyze(data)
    assert result["state"] == "Failure"
    assert result["invalidation"]["reason"] == "support_broken"
    assert result["trigger"] is None


def test_tick_direction_requires_reconciled_execution_volume_and_gates_strength():
    from tools import intraday_t0

    data = ready_session()
    data["tick_side_basis"] = "exchange aggressor flag"
    data["ticks"] = [
        {"timestamp": bar["timestamp"], "side": side, "volume": qty}
        for bar in data["bars"][21:]
        for side, qty in [("buy", 900), ("sell", 600)]
    ]
    result = intraday_t0.analyze(data)
    assert result["support_level"] == "strong"
    assert result["metrics"]["aggressive_buy_volume"] == 2700
    assert result["metrics"]["aggressive_sell_volume"] == 1800
    assert result["metrics"]["aggression_ratio"] == 0.2
    assert result["quantity"]["buy_shares"] == result["quantity"]["sell_shares"] == 300

    for tick in data["ticks"]:
        tick["side"] = "sell" if tick["side"] == "buy" else "buy"
    result = intraday_t0.analyze(data)
    assert result["support_level"] == "weak"
    assert result["metrics"]["aggression_ratio"] == -0.2
    data["ticks"].pop()
    result = intraday_t0.analyze(data)
    assert result["support_level"] == "weak"
    assert result["metrics"]["aggression_ratio"] is None
    assert result["metrics"]["unclassified_volume"] == 600


def test_confirmation_is_actionable_once_and_limit_down_leaves_unpaired():
    from tools import intraday_t0

    data = ready_session()
    assert intraday_t0.analyze(data)["quantity"] is not None
    for close in (10.23, 10.75, 9.90, 9.90):
        extend(data, close)
    assert intraday_t0.analyze(data)["quantity"] is None
    result = intraday_t0.backtest(
        {
            "sessions": [{**data, "price_limits": {"lower": 9.90, "upper": 11}}],
            "order": data["order"],
            "out_of_sample_from": "2026-11-30",
        }
    )
    assert result["sessions"][0]["status"] == "unpaired"
    trade = result["trades"][0]
    assert trade["unpaired_shares"] == trade["buy_shares"] == 300
    assert trade["sell_shares"] == 0 and trade["net_pnl"] is None


def test_zero_volume_bar_cannot_confirm_or_create_actionable_quantity():
    from tools import intraday_t0

    data = ready_session()
    data["bars"][-1].update(open=10.18, high=10.18, low=10.18, close=10.18, volume=0)
    result = intraday_t0.analyze(data)
    assert result["metrics"]["hold_vwap"] is False
    assert result["quantity"] is None


def test_replay_later_missing_bar_preserves_earlier_entry():
    from tools import intraday_t0

    data = ready_session()
    for close in (10.22, 10.75, 10.78, 10.80):
        extend(data, close)
    data["bars"].pop(25)
    result = intraday_t0.backtest(
        {
            "sessions": [{**data, "price_limits": {"lower": 9, "upper": 11}}],
            "order": data["order"],
            "out_of_sample_from": "2026-11-30",
        }
    )
    assert result["sessions"][0]["status"] == "unpaired"
    assert result["sessions"][0]["data_gap_at"] == "2026-11-30T09:56:00+08:00"
    assert result["trades"][0]["buy_shares"] == 300


def test_recovery_uses_the_current_bar_low_even_after_repair():
    from tools import intraday_t0

    result = intraday_t0.analyze(session())
    assert result["metrics"]["vwap"] < session()["bars"][-1]["low"]
    assert result["metrics"]["recovery"] is None
    assert result["state"] == "Acceptance"


def test_replay_time_stop_requires_lack_of_continuation():
    from tools import intraday_t0

    data = ready_session()
    for close in (10.22, 10.24, 10.25, 10.26, 10.27, 10.28, 10.29, 10.75, 10.78):
        extend(data, close)
    result = intraday_t0.backtest(
        {
            "sessions": [{**data, "price_limits": {"lower": 9, "upper": 11}}],
            "order": data["order"],
            "out_of_sample_from": "2026-11-30",
        }
    )
    assert result["trades"][0]["exit_reason"] == "target_close"
    assert result["trades"][0]["exit"]["bar_end"] == data["bars"][-1]["timestamp"]


def test_replay_inherits_top_level_period():
    from tools import intraday_t0

    data = ready_session()
    start = datetime.fromisoformat("2026-11-30T09:30:00+08:00")
    for i, bar in enumerate(data["bars"]):
        bar["timestamp"] = (start + timedelta(minutes=5 * (i + 1))).isoformat()
    del data["period"]
    result = intraday_t0.backtest(
        {"period": "5m", "sessions": [data], "order": data["order"], "out_of_sample_from": "2026-11-30"}
    )
    assert result["sessions"][0]["signal_at"] == "2026-11-30T11:30:00+08:00"


def test_intraday_invalid_arguments_are_error_json():
    proc = subprocess.run([sys.executable, str(CLI), "wrong"], capture_output=True, text=True)
    assert proc.returncode != 0
    assert json.loads(proc.stdout)["error"]


def test_replay_tries_next_executable_open_when_the_first_has_no_trades():
    from tools import intraday_t0

    data = ready_session()
    extend(data, 10.22, volume=0)
    for close in (10.24, 10.75, 10.78):
        extend(data, close)
    result = intraday_t0.backtest(
        {
            "sessions": [{**data, "price_limits": {"lower": 9, "upper": 11}}],
            "order": data["order"],
            "out_of_sample_from": "2026-11-30",
        }
    )
    assert result["trades"][0]["entry"]["bar_end"] == data["bars"][25]["timestamp"]
    assert result["trades"][0]["buy_shares"] == result["trades"][0]["sell_shares"] == 300


def test_replay_skips_limit_up_open_before_evaluating_the_next_price():
    from tools import intraday_t0

    data = ready_session()
    for close in (11.00, 10.22, 10.75, 10.78):
        extend(data, close)
    result = intraday_t0.backtest({"sessions": [data], "order": data["order"], "out_of_sample_from": "2026-11-30"})
    assert result["sessions"][0]["status"] == "paired"
    assert result["trades"][0]["entry"]["bar_end"] == data["bars"][25]["timestamp"]

    data["bars"][24].update(open=10.80, high=10.80, low=10.80, close=10.80)
    result = intraday_t0.backtest({"sessions": [data], "order": data["order"], "out_of_sample_from": "2026-11-30"})
    assert result["sessions"][0]["status"] == "entry_outside_risk_budget"
    assert result["trades"] == []


def test_drawdown_uses_the_cash_that_actually_enters_the_sample():
    from tools import intraday_t0

    data = ready_session()
    for close in (10.22, 10.75, 10.78):
        extend(data, close)
    data["price_limits"] = {"lower": 9, "upper": 11}
    second = {
        **data,
        "bars": [{**b, "timestamp": b["timestamp"].replace("11-30", "12-01")} for b in data["bars"]],
        "support": {**data["support"], "as_of": data["support"]["as_of"].replace("11-30", "12-01")},
    }
    for key in ("benchmark_bars", "sector_bars"):
        second[key] = [{**b, "timestamp": b["timestamp"].replace("11-30", "12-01")} for b in data[key]]
    result = intraday_t0.backtest(
        {"sessions": [data, second], "order": data["order"], "out_of_sample_from": "2026-12-01"}
    )
    trade = result["trades"][0]
    initial = data["order"]["cash"]
    drawdowns = result["samples"]
    oos = drawdowns["out_of_sample"]["metrics"]
    assert oos["starting_cash_cny"] == initial + trade["net_pnl"]
    assert oos["max_drawdown"] < drawdowns["in_sample"]["metrics"]["max_drawdown"]


def test_replay_with_gap_before_support_time_marks_session_unavailable():
    from tools import intraday_t0

    data = ready_session()
    data["support"]["as_of"] = data["bars"][10]["timestamp"]
    missing = data["bars"].pop(5)["timestamp"]
    result = intraday_t0.backtest({"sessions": [data], "order": data["order"], "out_of_sample_from": "2026-11-30"})
    assert result["trades"] == []
    assert result["sessions"][0]["status"] == "unavailable"
    assert result["sessions"][0]["data_gap_at"] == missing


def test_sample_screen_requires_price_limit_coverage_and_enough_trades_per_regime():
    from tools import intraday_t0

    data = ready_session()
    for close in (10.22, 10.75, 10.78):
        extend(data, close)
    sessions = []
    for n in range(31):
        start = datetime.fromisoformat("2026-01-05T09:30:00+08:00") + timedelta(weeks=n)
        timestamps = [(start + timedelta(minutes=minute)).isoformat() for minute in (*range(1, 121), *range(211, 331))]
        flat = {"open": 10.78, "high": 10.79, "low": 10.77, "close": 10.78, "volume": 1000}
        bars = [
            {**(data["bars"][i] if i < len(data["bars"]) else flat), "timestamp": timestamp}
            for i, timestamp in enumerate(timestamps)
        ]
        context = [{"timestamp": timestamp, "close": 100} for timestamp in timestamps]
        entry = {
            "bars": bars,
            "support": {**data["support"], "as_of": start.isoformat()},
            "benchmark_bars": context,
            "sector_bars": context,
            "target_price": 10.75,
            "regime": "rally" if n == 1 else "sideways",
        }
        if n < 30:
            entry["price_limits"] = {"lower": 9, "upper": 11}
        sessions.append(entry)
    control = intraday_t0.backtest(
        {"sessions": sessions[:30], "order": data["order"], "out_of_sample_from": "2026-01-01"}
    )["samples"]["out_of_sample"]
    assert control["validation_status"] == "sample_screen_passed"
    assert set(control["by_regime"]) == {"sideways", "rally"}
    assert all(metrics["validation_status"] == "unverified" for metrics in control["by_regime"].values())

    unlabeled = [{k: v for k, v in row.items() if k != "regime"} for row in sessions[:30]]
    unknown = intraday_t0.backtest({"sessions": unlabeled, "order": data["order"], "out_of_sample_from": "2026-01-01"})[
        "samples"
    ]["out_of_sample"]
    assert unknown["validation_status"] == "sample_screen_passed"
    assert unknown["by_regime"]["unknown"]["total_trades"] == 30
    assert unknown["by_regime"]["unknown"]["validation_status"] == "unverified"

    result = intraday_t0.backtest({"sessions": sessions, "order": data["order"], "out_of_sample_from": "2026-01-01"})
    sample = result["samples"]["out_of_sample"]
    assert sample["metrics"]["total_trades"] == 30
    assert result["sessions"][-1]["status"] == "price_limits_missing"
    assert sample["validation_status"] == "unverified"
    assert sample["by_regime"]["rally"]["validation_status"] == "unverified"

    sessions[-1]["support"]["price"] = 9
    for key in ("benchmark_bars", "sector_bars", "target_price"):
        del sessions[-1][key]
    result = intraday_t0.backtest({"sessions": sessions, "order": data["order"], "out_of_sample_from": "2026-01-01"})
    assert result["sessions"][-1]["status"] == "no_signal"
    assert result["samples"]["out_of_sample"]["validation_status"] == "unverified"


def test_hold_vwap_evidence_survives_independent_support_failure():
    from tools import intraday_t0

    data = ready_session()
    data["bars"][22]["low"] = 9.80
    result = intraday_t0.analyze(data)
    assert result["invalidation"]["reason"] == "support_broken"
    assert result["metrics"]["hold_vwap"] is True
    assert result["acceptance"] is None
    assert result["quantity"] is None


def test_replay_cannot_enter_against_an_unreachable_daily_target():
    from tools import intraday_t0

    data = ready_session()
    for close in (10.22, 10.28, 10.30):
        extend(data, close)
    result = intraday_t0.backtest(
        {
            "sessions": [{**data, "price_limits": {"lower": 9, "upper": 10.30}}],
            "order": data["order"],
            "out_of_sample_from": "2026-11-30",
        }
    )
    assert result["trades"] == []
    assert "price_limits_block_trade_plan" in result["sessions"][0]["reasons"]


def test_pairing_can_use_a_lot_when_cash_exactly_covers_price_and_min_fee():
    from tools import intraday_t0

    data = ready_session()
    for bar in data["bars"]:
        for field in ("open", "high", "low", "close"):
            bar[field] = round(bar[field] - 2.07, 2)
    data["support"]["price"] = 7.93
    data["target_price"] = 8.68
    data["price_limits"] = {"lower": 7, "upper": 9}
    data["order"].update(cash=2444, slippage_bps=0)
    assert intraday_t0.analyze(data)["quantity"]["buy_shares"] == 300
    data["order"]["cash"] -= 0.01
    assert intraday_t0.analyze(data)["quantity"]["buy_shares"] == 200


def test_observation_requires_reachable_prices_before_proposing_quantity():
    from tools import intraday_t0

    data = ready_session()
    data["target_price"] = 12
    data["price_limits"] = {"lower": 9, "upper": 11}
    result = intraday_t0.analyze(data)
    assert result["support_level"] == "strong"
    assert result["quantity"] is None
    assert "price_limits_block_trade_plan" in result["no_trade_conditions"]

    del data["price_limits"]
    result = intraday_t0.analyze(data)
    assert result["quantity"] is None
    assert "price_limits_missing" in result["no_trade_conditions"]


def test_trade_plan_checks_stop_after_slippage_against_the_lower_limit():
    from tools import intraday_t0

    data = ready_session()
    data["price_limits"] = {"lower": 9.93, "upper": 12.13}
    data["target_price"] = 11
    data["order"]["slippage_bps"] = 100

    observed = intraday_t0.analyze(data)
    assert observed["support_level"] == "strong"
    assert observed["quantity"] is None
    assert "price_limits_block_trade_plan" in observed["no_trade_conditions"]

    for close in (10.22, 9.94, 9.94, 9.94):
        extend(data, close)
    replay = intraday_t0.backtest({"sessions": [data], "order": data["order"], "out_of_sample_from": "2026-11-30"})
    assert replay["trades"] == []
    assert "price_limits_block_trade_plan" in replay["sessions"][0]["reasons"]

    data["price_limits"]["lower"] = 9.94
    data["order"]["slippage_bps"] = 0
    observed = intraday_t0.analyze({**data, "bars": data["bars"][:24]})
    assert "price_limits_block_trade_plan" in observed["no_trade_conditions"]
