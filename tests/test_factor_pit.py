import json
import subprocess
import sys
from pathlib import Path

import pytest

TOOLS = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))

import stateless_analysis as sa  # noqa: E402
from _research_factors import neutralize_cross_section  # noqa: E402


def panel_input():
    return {
        "factor": "quality",
        "horizon": 1,
        "groups": 2,
        "datasets": [
            {
                "symbol": sym,
                "price_basis": "adj",
                "bars": [
                    {"date": "2023-12-28", "close": 10},
                    {"date": "2023-12-29", "close": 11 + i},
                    {"date": "2024-01-02", "close": 12 + i},
                ],
            }
            for i, sym in enumerate(["AAA", "BBB", "CCC"])
        ],
        "fundamental_panels": [
            {"symbol": sym, "records": [{"filed_date": "2023-10-01", "metrics": metrics}]}
            for sym, metrics in zip(
                ["AAA", "BBB", "CCC"], [{"roe": 0.1, "roic": 0.6}, {"roe": 0.2}, {"cash_conversion": 1.2}]
            )
        ],
    }


def test_cli_uses_one_comparable_metric_per_observation():
    proc = subprocess.run(
        [sys.executable, str(TOOLS / "stateless_analysis.py"), "factor"],
        input=json.dumps(panel_input()),
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, proc.stdout
    result = json.loads(proc.stdout)
    assert result["metrics_used"] == ["roe"]
    assert result["periods"][0]["n"] == 2
    assert result["periods"][0]["rank_ic"] == pytest.approx(1)


def test_panels_use_canonical_symbols_before_checking_duplicates():
    p = panel_input()
    p["fundamental_panels"][0]["symbol"] = "aaa"
    assert sa.factor(p)["periods"][0]["n"] == 2
    p["fundamental_panels"].append(dict(p["fundamental_panels"][0], symbol="AAA"))
    with pytest.raises(ValueError, match="duplicate symbol"):
        sa.factor(p)


@pytest.mark.parametrize(
    "options",
    [
        {"subperiod_mode": "yearly"},
        {"subperiods": [{"label": "2023", "start_date": "2023-01-01", "end_date": "2023-12-31"}]},
    ],
)
def test_subperiod_excludes_returns_realized_after_boundary(options):
    bucket = sa.factor(panel_input() | options)["subperiod_comparison"][0]
    assert bucket["periods_count"] == 1
    assert bucket["mean_rank_ic"] == pytest.approx(1)
    assert bucket["end_date"] >= "2023-12-29"


def test_joint_regression_uses_complete_peers_for_both_dimensions():
    scores = neutralize_cross_section(
        [1, 3, 5, 9, 100], ["A", "A", "B", "B", "A"], [1, 2, 4, 8, None], ["sector", "market_cap"]
    )
    assert scores[:4] == pytest.approx([0.5, -0.5, -0.5, 0.5])
    assert scores[4] is None


@pytest.mark.parametrize(
    "params",
    [{"factor": "value"}, {"factor": "expectation"}, {"factor": "return"}, {"factor": "quality", "metric": "roic"}],
)
def test_unsupported_sec_metric_rejected_before_network(params, monkeypatch):
    monkeypatch.setattr("_research_signals.fetch_dataset", lambda *_: pytest.fail("unexpected quote request"))
    with pytest.raises(ValueError, match="fundamental_panels.*roe"):
        sa.factor({"symbols": ["AAA", "BBB"], "groups": 2, "horizon": 1, **params})


def test_reject_future_report_end():
    p = panel_input()
    p["fundamental_panels"][0]["records"][0]["period_end"] = "2024-01-01"
    with pytest.raises(ValueError, match="period_end"):
        sa.factor(p)


def test_late_amendment_does_not_replace_more_recent_report():
    p = panel_input()
    records = p["fundamental_panels"][0]["records"]
    records[0]["period_end"] = "2023-09-30"
    records.append({"filed_date": "2023-11-01", "period_end": "2023-06-30", "metrics": {"roe": 1}})
    assert sa.factor(p)["periods"][0]["rank_ic"] == pytest.approx(1)


def test_hermes_factor_with_and_without_optional_panel():
    from hermes import tools

    p = panel_input()
    price = {"factor": "momentum", "datasets": p["datasets"], "lookback": 1, "groups": 2, "horizon": 1}
    original = json.loads(tools.evaluate_factor(price))
    assert "pit_source" not in original and original["periods"][0]["n"] == 3
    result = json.loads(tools.evaluate_factor(p | {"metric": "roe", "direction": -1, "subperiod_mode": "yearly"}))
    assert result["pit_source"] == "caller_pit_panels"
    assert result["subperiod_comparison"][0]["mean_rank_ic"] == pytest.approx(-1)


def test_unsupported_sec_metric_cli_returns_safe_actionable_error():
    p = {"factor": "quality", "metric": "private_metric", "symbols": ["AAA", "BBB"], "groups": 2, "horizon": 1}
    proc = subprocess.run(
        [sys.executable, str(TOOLS / "stateless_analysis.py"), "factor"],
        input=json.dumps(p),
        capture_output=True,
        text=True,
    )
    assert proc.returncode != 0
    error = json.loads(proc.stdout)["error"]
    assert "fundamental_panels" in error and "roe" in error
    assert "private_metric" not in error


@pytest.mark.parametrize("kind,metric", [("value", "pe"), ("risk", "debt_to_equity")])
def test_explicit_metric_preserves_scoring(kind, metric):
    p = panel_input()
    p["factor"] = kind
    for i, panel in enumerate(p["fundamental_panels"], 1):
        panel["records"][0]["metrics"] = {metric: i * 10}
    assert sa.factor(p)["periods"][0]["rank_ic"] == pytest.approx(-1)
    assert sa.factor(dict(p, metric=metric))["periods"] == sa.factor(p)["periods"]
    assert sa.factor(dict(p, metric=metric, direction=-1))["periods"][0]["rank_ic"] == pytest.approx(1)


def test_mixed_period_metadata_rejected_within_symbol():
    p = panel_input()
    p["fundamental_panels"][0]["records"].append(
        {"filed_date": "2023-11-02", "period_end": "2023-09-30", "metrics": {"roe": 0.5}}
    )
    with pytest.raises(ValueError, match="period_end"):
        sa.factor(p)


@pytest.mark.parametrize("scale", [1, 1e-16])
def test_size_residual_roundoff_is_not_a_signal(scale):
    def residuals(middle):
        return neutralize_cross_section(
            [0.1 * scale, middle * scale, 0.3 * scale], [None] * 3, [1e8, 2e8, 4e8], ["market_cap"]
        )

    assert residuals(0.2) == [0, 0, 0]
    assert residuals(0.200001)[1] > 0
