"""Tests for extended validate_backtest robustness analytics (Q2)."""

import json
import math
import subprocess
import sys
from datetime import date, timedelta
from pathlib import Path

import pytest

from tools import stateless_analysis

SCRIPT = Path(__file__).resolve().parent.parent / "tools" / "stateless_analysis.py"


def _make_bars(days: int = 260, *, start: date = date(2024, 1, 2), drift: float = 0.001, gap_at: int | None = None):
    bars = []
    cur = start
    price = 100.0
    for i in range(days):
        if gap_at is not None and i == gap_at:
            cur += timedelta(days=20)
        while cur.weekday() >= 5:
            cur += timedelta(days=1)
        wave = math.sin(i / 6.0) * 0.025
        open_p = round(price, 4)
        close_p = round(max(1.0, price * (1.0 + drift + wave)), 4)
        high_p = round(max(open_p, close_p) * 1.01, 4)
        low_p = round(min(open_p, close_p) * 0.99, 4)
        bars.append(
            {
                "date": cur.isoformat(),
                "open": open_p,
                "high": high_p,
                "low": low_p,
                "close": close_p,
                "volume": 1000000,
            }
        )
        price = close_p
        cur += timedelta(days=1)
    return bars


def _rsi_strategy(
    low_th: float = 45, high_th: float = 60, *, commission: float = 0.002, slippage: float = 0.001, stamp_tax=0.0
):
    sim = {"execution": "next_open", "commission": commission, "slippage": slippage}
    if stamp_tax is not ...:
        sim["stamp_tax"] = stamp_tax
    return {
        "name": f"rsi_{low_th}_{high_th}",
        "strategy": {
            "simulation": sim,
            "entry": {
                "logic": "all",
                "conditions": [{"indicator": "rsi", "period": 14, "operator": "<", "value": low_th}],
            },
            "exit": {
                "logic": "any",
                "conditions": [{"indicator": "rsi", "period": 14, "operator": ">", "value": high_th}],
            },
            "position": {"size": 0.95},
        },
    }


def test_robustness_includes_cost_yearly_regime_benchmark_and_bias_checks():
    bars = _make_bars(280, start=date(2024, 1, 2), drift=0.0012)
    bench = _make_bars(280, start=date(2024, 1, 2), drift=0.0004)
    payload = {
        "datasets": [{"symbol": "AAPL", "price_basis": "qfq", "bars": bars}],
        "strategies": [_rsi_strategy(45, 58), _rsi_strategy(40, 62)],
        "train_bars": 90,
        "test_bars": 45,
        # Intentionally unsorted with duplicate to verify sorting & deduplication
        "cost_multipliers": [4.0, 1.0, 2.0, 1.0],
        "benchmark_bars": bench,
        "benchmark_symbol": "SPY",
    }

    res = stateless_analysis.robustness(payload)
    assert res["selection_metric"] == "training total_return"
    assert res["data_quality"]["as_of"] == bars[-1]["date"]

    ds = res["datasets"][0]
    assert len(ds["folds"]) >= 1
    assert len(ds["sensitivity"]) == 2

    # 1. Cost sensitivity is sorted, deduplicated, and 1.0x matches sensitivity baseline exactly
    cs = ds["cost_sensitivity"]["rsi_45_58"]
    assert [s["multiplier"] for s in cs["scenarios"]] == [1.0, 2.0, 4.0]
    base_sens = next(s for s in ds["sensitivity"] if s["name"] == "rsi_45_58")
    assert cs["scenarios"][0]["final_equity"] == base_sens["final_equity"]
    assert cs["scenarios"][0]["commission_paid"] <= cs["scenarios"][-1]["commission_paid"]

    # 2. Yearly breakdown counts real closed trades (> 0) across 2024 and 2025
    yearly = ds["yearly_breakdown"]["rsi_45_58"]
    years = [y["year"] for y in yearly]
    assert "2024" in years and "2025" in years
    assert sum(y["closed_trades"] for y in yearly) > 0

    # 3. Regime breakdown uses supplied benchmark
    rb = ds["regime_breakdown"]["rsi_45_58"]
    assert rb["reference"] == "SPY"
    assert rb["total_aligned_days"] > 100
    assert len(rb["regimes"]) >= 1

    # 4. Benchmark attribution
    ba = ds["benchmark_attribution"]["rsi_45_58"]
    assert ba["available"] is True
    assert ba["benchmark_symbol"] == "SPY"
    assert ba["aligned_days"] > 200
    assert ba["excess_return_pct"] == pytest.approx(ba["strategy_return_pct"] - ba["benchmark_return_pct"], abs=1e-3)
    assert ba["beta"] is not None
    assert ba["tracking_error_pct"] is not None

    # 5. Bias checks
    codes = {c["code"]: c for c in ds["bias_checks"]}
    assert codes["lookahead_execution"]["status"] == "pass"
    assert codes["survivorship_bias"]["status"] == "unverifiable"
    assert codes["missing_trading_dates"]["status"] == "pass"


def test_robustness_a_share_null_stamp_tax_matches_baseline_and_detects_gap():
    bars = _make_bars(200, start=date(2024, 6, 3), drift=0.0005, gap_at=80)
    payload = {
        "datasets": [{"symbol": "600519", "price_basis": "qfq", "bars": bars}],
        "strategies": [_rsi_strategy(45, 58, stamp_tax=None)],
        "train_bars": 80,
        "test_bars": 40,
    }
    res = stateless_analysis.robustness(payload)
    ds = res["datasets"][0]
    assert ds["cost_sensitivity"]["rsi_45_58"]["base_costs"]["stamp_tax"] == 0.0
    assert ds["cost_sensitivity"]["rsi_45_58"]["scenarios"][0]["final_equity"] == ds["sensitivity"][0]["final_equity"]
    assert ds["benchmark_attribution"]["rsi_45_58"] == {"available": False, "reason": "no_benchmark_supplied"}
    assert "benchmark" in res["data_quality"]["missing"]
    codes = {c["code"]: c for c in ds["bias_checks"]}
    assert codes["missing_trading_dates"]["status"] == "warn"


def test_robustness_cli_exit_codes_and_error_json():
    bars = _make_bars(120)
    valid_payload = {
        "datasets": [{"symbol": "AAPL", "price_basis": "qfq", "bars": bars}],
        "strategies": [_rsi_strategy()],
        "train_bars": 60,
        "test_bars": 30,
    }
    ok = subprocess.run(
        [sys.executable, str(SCRIPT), "robustness"],
        input=json.dumps(valid_payload),
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert ok.returncode == 0
    out = json.loads(ok.stdout)
    assert "cost_sensitivity" in out["datasets"][0]

    bad_payload = {**valid_payload, "benchmark": "SPY", "benchmark_bars": bars}
    err = subprocess.run(
        [sys.executable, str(SCRIPT), "robustness"],
        input=json.dumps(bad_payload),
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert err.returncode != 0
    assert "error" in json.loads(err.stdout)
