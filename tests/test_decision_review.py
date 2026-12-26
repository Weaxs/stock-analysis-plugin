"""Offline decision review at the attribution CLI boundary."""

import pytest

from tests.test_stateless_analysis import check_extension, invoke


def review(**overrides):
    return {
        "symbol": "ABC",
        "prices": [
            {"date": "2025-01-02", "high": 110, "low": 65, "close": 80},
            {"date": "2025-01-03", "high": 150, "low": 75, "close": 100},
            {"date": "2025-01-06", "high": 125, "low": 90, "close": 120},
            {"date": "2025-01-07", "high": 140, "low": 65, "close": 132},
        ],
        "entry_date": "2025-01-03",
        "exit_date": "2025-01-06",
        "dca_interval": 2,
        **overrides,
    }


def test_close_to_close_excludes_entry_day_range_and_after_sale_moves(stateless_fixtures):
    code, result = invoke("attribution", {"decision_review": review()})
    assert code == 0
    check_extension(stateless_fixtures, "attribute_portfolio_return", "decision_review", review(), result)
    r = result["decision_review"]
    assert r["mfe"] == pytest.approx(0.25)
    assert r["mae"] == pytest.approx(-0.10)
    assert r["post_sale_return"] == pytest.approx(0.10)
    assert r["decision_return"] == pytest.approx(0.20)
    assert r["hold_return"] == pytest.approx(0.65)
    # One half deployed at 80 and the other at 120, both marked at 132.
    assert r["dca_return"] == pytest.approx(0.375)
    assert r["vs_hold"] == pytest.approx(-0.45)
    assert r["vs_dca"] == pytest.approx(-0.175)


def test_open_and_final_day_sale_distinguish_no_observations_from_flat_price():
    position = review()
    del position["exit_date"]
    code, result = invoke("attribution", {"decision_review": position})
    assert code == 0
    r = result["decision_review"]
    assert r["exit_date"] is None
    assert r["post_sale_return"] is None
    assert r["decision_return"] == pytest.approx(0.32)
    assert r["mfe"] == pytest.approx(0.40)
    assert r["mae"] == pytest.approx(-0.35)

    position["exit_date"] = "2025-01-07"
    code, result = invoke("attribution", {"decision_review": position})
    assert code == 0
    assert result["decision_review"]["post_sale_return"] is None


def test_per_trade_fees_apply_to_executions_only():
    code, result = invoke("attribution", {"decision_review": review(fee_rate=0.01)})
    assert code == 0
    r = result["decision_review"]
    # Initial budget of 101 buys one share, net sale proceeds are 118.8.
    assert r["decision_return"] == pytest.approx(17.8 / 101)
    assert r["hold_return"] == pytest.approx(64 / 101)
    assert r["dca_return"] == pytest.approx(36.5 / 101)
    assert r["post_sale_return"] == pytest.approx(0.10)


@pytest.mark.parametrize(
    "overrides",
    [
        {"entry_date": "2025-01-05"},
        {"exit_date": "2025-01-03"},
        {"exit_date": "2025-01-02"},
        {"dca_interval": True},
        {"dca_interval": 0},
        {"fee_rate": -0.01},
        {"entry_price": 97},
        {"prices": list(reversed(review()["prices"]))},
        {"prices": [review()["prices"][0], *review()["prices"]]},
        {"prices": [review()["prices"][0], dict(review()["prices"][1], high=99), *review()["prices"][2:]]},
    ],
)
def test_invalid_dates_ranges_and_execution_assumptions_fail(overrides):
    code, result = invoke("attribution", {"decision_review": review(**overrides)})
    assert code != 0
    assert result["error"]
