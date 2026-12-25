"""Tests for prioritized watchlist snapshot digest (Q3)."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

from tools import stateless_analysis

SCRIPT = Path(__file__).resolve().parent.parent / "tools" / "stateless_analysis.py"


def test_snapshot_prioritizes_thesis_risk_first_trigger_gap_and_other():
    previous = {
        "as_of": "2026-03-02",
        "600519": {"price": 1520.0, "trend": "bullish", "risk_level": "low", "buy_signal": False, "pe": 22.0},
        "AAPL": {"price": 210.0, "risk_level": "low", "buy_signal": None, "anomaly_error": None, "anomalies": []},
    }
    current = {
        "as_of": "2026-03-03",
        "600519": {"price": 1480.0, "trend": "bearish", "risk_level": "high", "buy_signal": True, "pe": None},
        "AAPL": {
            "price": 211.0,
            "risk_level": {"error": "risk provider down"},
            "buy_signal": True,
            "anomaly_error": "Anomaly data unavailable",
            "anomalies": [],
        },
    }
    rules = [
        {"symbol": "600519", "field": "price", "op": "<=", "value": 1500, "label": "触及目标买点"},
        {"symbol": "AAPL", "field": "pe", "op": "<", "value": 25, "label": "PE低估"},
    ]

    res = stateless_analysis.snapshot({"previous": previous, "current": current, "rules": rules})
    assert isinstance(res["changes"], list) and len(res["changes"]) > 0
    assert isinstance(res["warnings"], list)

    digest = res["digest"]
    assert digest["counts"]["thesis_changes"] == 1
    assert digest["thesis_changes"][0]["path"] == "/600519/trend"
    assert digest["counts"]["risks"] == 1
    assert digest["risks"][0]["path"] == "/600519/risk_level"

    # First triggered includes 600519 buy_signal (False -> True) and explicit price <= 1500 rule;
    # AAPL buy_signal (None -> True, recovered) MUST be evidence_gap, not first_triggered.
    first_paths = {item["path"] for item in digest["first_triggered"]}
    assert first_paths == {"/600519/buy_signal", "/600519/price"}

    gap_paths = {item["path"] for item in digest["evidence_gaps"]}
    assert {"/600519/pe", "/AAPL/risk_level", "/AAPL/buy_signal", "/AAPL/anomaly_error", "/AAPL/pe"} <= gap_paths

    ranks = [item["priority_rank"] for item in res["prioritized_changes"]]
    assert ranks == sorted(ranks)
    assert res["data_quality"]["as_of"] == "2026-03-03"


def test_snapshot_removed_fields_and_bool_int_rule_safety():
    previous = {"600519": {"anomaly_count": 0, "risk_level": "high", "nested": {"score": 10}}}
    current = {"600519": {"anomaly_count": 1, "nested": {"score": 20}}}
    rules = [
        {"symbol": "600519", "field": "anomaly_count", "op": "==", "value": True, "label": "bool_not_int"},
        {"symbol": "600519", "field": "nested.score", "op": ">=", "value": 15, "label": "dotted_pointer"},
    ]
    res = stateless_analysis.snapshot({"previous": previous, "current": current, "rules": rules})
    # Removed risk_level is evidence_gap (not risk cleared)
    assert any(g["path"] == "/600519/risk_level" for g in res["digest"]["evidence_gaps"])
    assert "/600519/risk_level" not in {r["path"] for r in res["digest"]["risks"]}
    # anomaly_count=1 must NOT match value=True; nested.score emits RFC 6901 pointer /600519/nested/score
    assert [i["path"] for i in res["digest"]["first_triggered"]] == ["/600519/nested/score"]


def test_snapshot_rule_already_met_and_missing_baseline():
    res_already = stateless_analysis.snapshot(
        {
            "previous": {"600519": {"price": 1450.0}},
            "current": {"600519": {"price": 1440.0}},
            "rules": [{"symbol": "600519", "field": "price", "op": "<=", "value": 1500}],
        }
    )
    assert res_already["digest"]["first_triggered"] == []

    res_missing = stateless_analysis.snapshot(
        {
            "previous": {"600519": {}},
            "current": {"600519": {"price": 1440.0}},
            "rules": [{"symbol": "600519", "field": "price", "op": "<=", "value": 1500}],
        }
    )
    assert res_missing["digest"]["first_triggered"] == []
    assert any(g["status"] == "rule_baseline_missing" for g in res_missing["digest"]["evidence_gaps"])


@pytest.mark.parametrize(
    "bad_rule",
    [
        {"symbol": "600519", "field": "price", "op": "~=", "value": 95},
        {"symbol": "600519", "field": "...", "op": "<=", "value": 95},
        {"symbol": "600519", "field": "price", "op": "<=", "value": None},
    ],
)
def test_snapshot_cli_rejects_invalid_rules_with_nonzero_exit(bad_rule):
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), "snapshot"],
        input=json.dumps(
            {"previous": {"600519": {"price": 100}}, "current": {"600519": {"price": 90}}, "rules": [bad_rule]}
        ),
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert proc.returncode != 0
    assert "error" in json.loads(proc.stdout)


def test_snapshot_edge_cases_unavailable_nested_trend_error_parent_slash_dot_and_false_baseline():
    previous = {
        "AAPL": {"risk_level": "low", "trend": {"overall": "bullish"}, "risk": {"risk_score": 20}},
        "00700.HK": {"price": 210.0},
    }
    current = {
        "AAPL": {
            "risk_level": "unknown",
            "new_null_risk": None,
            "trend": {"overall": "bearish"},
            "risk": {"error": "refresh failed", "risk_score": 80},
        },
        "00700.HK": {"price": 195.0},
        "MSFT": {"price": 10.0},
    }
    rules = [
        # Must NOT penetrate error-bearing parent block {"error": ..., "risk_score": 80}
        {"symbol": "AAPL", "field": "risk.risk_score", "op": ">=", "value": 70, "label": "risk_spike"},
        # Slash-delimited path must preserve dots in symbol segment 00700.HK
        {"field": "/00700.HK/price", "op": "<=", "value": 200.0, "label": "tencent_entry"},
        # Missing previous baseline with current False must still record rule_baseline_missing
        {"symbol": "MSFT", "field": "price", "op": ">", "value": 20.0, "label": "msft_breakout"},
    ]
    res = stateless_analysis.snapshot({"previous": previous, "current": current, "rules": rules})
    digest = res["digest"]

    # 1. Nested trend.overall reversal lands in thesis_changes
    assert any(c["path"] == "/AAPL/trend/overall" for c in digest["thesis_changes"])
    # 2. "unknown" sentinel and newly added null land in evidence_gaps (not risks/other)
    gap_paths = {g["path"] for g in digest["evidence_gaps"]}
    assert "/AAPL/risk_level" in gap_paths
    assert "/AAPL/new_null_risk" in gap_paths
    assert "/AAPL/risk_level" not in {r["path"] for r in digest["risks"]}
    assert "/AAPL/new_null_risk" in res["data_quality"]["missing"]
    # 3. Error parent stops rule lookup -> rule_unverifiable, NOT first_triggered
    assert any(g.get("rule") == "risk_spike" and g["status"] == "rule_unverifiable" for g in digest["evidence_gaps"])
    assert not any(t.get("rule") == "risk_spike" for t in digest["first_triggered"])
    # 4. Slash-delimited path with dot in symbol triggers correctly
    assert any(t.get("rule") == "tencent_entry" and t["path"] == "/00700.HK/price" for t in digest["first_triggered"])
    # 5. Missing baseline with current False still records rule_baseline_missing
    assert any(
        g.get("rule") == "msft_breakout" and g["status"] == "rule_baseline_missing" for g in digest["evidence_gaps"]
    )


def test_snapshot_top_level_trend_added_nested_gap_and_true_to_true_signal():
    # 1. Top-level /trend/overall without symbol wrapper -> thesis_changes (not other)
    res_top = stateless_analysis.snapshot(
        {"previous": {"trend": {"overall": "up"}}, "current": {"trend": {"overall": "down"}}}
    )
    assert any(c["path"] == "/trend/overall" for c in res_top["digest"]["thesis_changes"])

    # 2. Added object containing nested unavailable values -> evidence_gaps, healthy added -> other
    res_added = stateless_analysis.snapshot(
        {
            "previous": {},
            "current": {
                "AAPL": {"risk_level": None, "trend": "unknown"},
                "MSFT": {"price": 10},
            },
        }
    )
    assert any(g["path"] == "/AAPL" and g["status"] == "added" for g in res_added["digest"]["evidence_gaps"])
    assert "/AAPL" in res_added["data_quality"]["missing"]
    assert any(o["path"] == "/MSFT" for o in res_added["digest"]["other_changes"])

    # 3. Known true -> true signal transition (BUY -> STRONG_BUY) -> thesis_changes (not evidence_gap)
    res_sig = stateless_analysis.snapshot(
        {
            "previous": {"AAPL": {"buy_signal": {"value": "BUY"}}},
            "current": {"AAPL": {"buy_signal": {"value": "STRONG_BUY"}}},
        }
    )
    assert any(c["path"] == "/AAPL/buy_signal/value" for c in res_sig["digest"]["thesis_changes"])
    assert res_sig["digest"]["evidence_gaps"] == []
    assert res_sig["data_quality"]["missing"] == []

    # 4. Uppercase ticker META must be preserved as symbol="META" (not mistaken for lowercase "meta" root)
    res_meta = stateless_analysis.snapshot({"previous": {"META": {"price": 100}}, "current": {"META": {"price": 90}}})
    meta_change = res_meta["prioritized_changes"][0]
    assert meta_change["path"] == "/META/price"
    assert meta_change["symbol"] == "META"
