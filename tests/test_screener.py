import json

import numpy as np
import pandas as pd
import pytest

import tools.screener as screener
from tools.screener import (
    DEFAULT_FILTERS,
    _minmax,
    apply_filters,
    compute_scores,
    compute_sentiment,
    merge_filters,
    screen,
    sentiment_multiplier,
)


class TestMergeFilters:
    def test_cli_invalid_filter_exits_nonzero(self, monkeypatch, capsys):
        import sys

        monkeypatch.setattr(screener, "load_config", lambda *a: {"filters": {"pe_max": "bad"}})
        monkeypatch.setattr(sys, "argv", ["screener.py", "screen", "--config", "unused"])
        with pytest.raises(SystemExit) as exc:
            screener.main()
        assert exc.value.code == 1
        assert "error" in json.loads(capsys.readouterr().out)

    @pytest.mark.parametrize("filters", [{"price_max": 10}, {"pe_max": "bad"}, {"pe_max": float("nan")}])
    def test_invalid_filters_are_clean_errors(self, monkeypatch, filters):
        monkeypatch.setattr(screener, "fetch_snapshot", lambda *a: _snap([{"symbol": "AAPL", "price": 100, "pe": 50}]))
        monkeypatch.setattr(screener, "compute_sentiment", lambda *a: {"multiplier": 1})
        assert "error" in screen("US", top=20, config={"filters": filters})

    def test_explicit_unavailable_filter_is_not_claimed_as_applied(self, monkeypatch):
        monkeypatch.setattr(
            screener, "fetch_snapshot", lambda *a: _snap([{"symbol": "AAPL", "price": 100, "change_pct": 1}])
        )
        monkeypatch.setattr(screener, "compute_sentiment", lambda *a: {"multiplier": 1})
        result = screen("US", top=20, config={"filters": {"pe_max": 10}})
        assert "error" in result
        assert "pe" in result["error"]

    def test_defaults(self):
        result = merge_filters(None)
        assert result == DEFAULT_FILTERS

    def test_override(self):
        result = merge_filters({"filters": {"pe_max": 50}})
        assert result["pe_max"] == 50
        assert result["pe_min"] == 0

    def test_empty_config(self):
        result = merge_filters({})
        assert result == DEFAULT_FILTERS


class TestApplyFilters:
    def test_pe_filter(self):
        df = pd.DataFrame(
            {
                "pe": [10, 50, 150, -5],
                "pb": [2, 5, 8, 1],
                "market_cap": [1e10] * 4,
            }
        )
        filters = merge_filters(None)
        result = apply_filters(df, filters)
        assert len(result) == 2
        assert 150 not in result["pe"].values
        assert -5 not in result["pe"].values

    def test_no_matching(self):
        df = pd.DataFrame({"pe": [200, 300]})
        filters = merge_filters(None)
        result = apply_filters(df, filters)
        assert len(result) == 0

    def test_empty_df(self):
        df = pd.DataFrame(columns=["pe", "pb"])
        filters = merge_filters(None)
        result = apply_filters(df, filters)
        assert len(result) == 0


class TestMinmax:
    def test_uniform(self):
        s = pd.Series([5.0, 5.0, 5.0])
        result = _minmax(s)
        assert all(result == 50.0)

    def test_range(self):
        s = pd.Series([0.0, 50.0, 100.0])
        result = _minmax(s)
        assert abs(result.iloc[0] - 0) < 0.01
        assert abs(result.iloc[1] - 50) < 0.01
        assert abs(result.iloc[2] - 100) < 0.01


class TestComputeScores:
    def test_scores_computed(self):
        df = pd.DataFrame(
            {
                "pe": [10.0, 20.0, 30.0],
                "pb": [1.0, 2.0, 3.0],
                "change_pct": [5.0, 3.0, 1.0],
                "volume_ratio": [2.0, 1.5, 1.0],
                "turnover_rate": [3.0, 2.0, 1.0],
                "volume": [1e6, 8e5, 5e5],
            }
        )
        result = compute_scores(df)
        assert "value_score" in result.columns
        assert "momentum_score" in result.columns
        assert "liquidity_score" in result.columns
        assert "composite_score" in result.columns
        assert result["value_score"].iloc[0] > result["value_score"].iloc[2]

    def test_missing_columns(self):
        df = pd.DataFrame({"pe": [10.0, 20.0], "change_pct": [5.0, 3.0]})
        result = compute_scores(df)
        assert "composite_score" in result.columns

    @pytest.mark.parametrize("factor", ["pe", "pb"])
    def test_non_positive_valuation_multiples_never_get_top_value_score(self, factor):
        result = compute_scores(pd.DataFrame({factor: [-50.0, 10.0, 20.0]}))
        assert result["value_score"].tolist() == [0, 100, 0]


def _snapshot():
    return [
        {
            "symbol": "AAA",
            "name": "Alpha",
            "price": 10.0,
            "change_pct": 3.0,
            "volume": 1e6,
            "turnover": 1e9,
            "turnover_rate": 2.0,
            "pe": 10.0,
            "pb": 1.0,
            "market_cap": 1e10,
            "volume_ratio": 1.5,
        },
        {
            "symbol": "BBB",
            "name": "Beta",
            "price": 20.0,
            "change_pct": 1.0,
            "volume": 8e5,
            "turnover": 8e8,
            "turnover_rate": 1.5,
            "pe": 20.0,
            "pb": 2.0,
            "market_cap": 2e10,
            "volume_ratio": 1.2,
        },
        {
            "symbol": "CCC",
            "name": "Gamma",
            "price": 30.0,
            "change_pct": 0.5,
            "volume": 5e5,
            "turnover": 5e8,
            "turnover_rate": 1.0,
            "pe": 30.0,
            "pb": 3.0,
            "market_cap": 3e10,
            "volume_ratio": 0.8,
        },
    ]


def _snap(rows):
    """market_snapshot CLI shape around plain rows; non-list values (None / error dicts) pass through."""
    return {"market": "A", "total_stocks": len(rows), "rows": rows} if isinstance(rows, list) else rows


def _neutral_sentiment(multiplier=1.0):
    return {"score": 50.0, "level": "neutral", "signal": "yellow", "multiplier": multiplier}


def _patch_screen(monkeypatch, multiplier=1.0):
    monkeypatch.setattr(screener, "fetch_snapshot", lambda *a: _snap(_snapshot()))
    monkeypatch.setattr(screener, "compute_sentiment", lambda market: _neutral_sentiment(multiplier))


class TestSentimentMultiplier:
    def test_endpoints(self):
        assert sentiment_multiplier(0) == 0.8
        assert sentiment_multiplier(100) == 1.2

    def test_midpoint(self):
        assert sentiment_multiplier(50) == 1.0


class TestComputeSentiment:
    def test_degrades_on_fetch_failure(self, monkeypatch):
        monkeypatch.setattr(screener, "_fetch_json", lambda args, timeout=30: None)
        result = compute_sentiment("A")
        assert result == {"score": None, "level": "unknown", "signal": None, "multiplier": 1.0}

    def test_degrades_on_error_dict(self, monkeypatch):
        monkeypatch.setattr(screener, "_fetch_json", lambda args, timeout=30: {"error": "boom"})
        result = compute_sentiment("US")
        assert result["multiplier"] == 1.0
        assert result["level"] == "unknown"

    def test_unknown_market(self):
        result = compute_sentiment("JP")
        assert result["multiplier"] == 1.0

    @staticmethod
    def _fetch(stats, index_change, data_as_of=None):
        calls = []

        def fetch(args, timeout=30):
            calls.append(args)
            return (
                stats
                if args[0] == "market_stats"
                else [{"code": "sh000001", "change_pct": index_change, "data_as_of": data_as_of}]
            )

        return calls, fetch

    @pytest.mark.parametrize("phase_reason", ["trading_day", "assumed_trading_day (calendar unavailable)"])
    def test_a_share_uses_market_stats_and_indices(self, monkeypatch, phase_reason):
        monkeypatch.setattr(
            "trading_calendar.market_phase",
            lambda market: {"date": "2026-12-11", "phase": "afternoon", "trading_day_reason": phase_reason},
        )
        stats = {
            "trade_date": "2026-12-11",
            "up_count": 80,
            "down_count": 20,
            "limit_up_count": 30,
            "limit_down_count": 10,
        }
        calls, fetch = self._fetch(stats, 2.0, "2026-12-11T07:00:00Z")
        monkeypatch.setattr(screener, "_fetch_json", fetch)
        result = compute_sentiment("A")
        assert ["market_stats", "--market", "A"] in calls
        if phase_reason != "trading_day":
            assert result["score"] is None
            assert result["multiplier"] == 1.0
            assert any("session date is unconfirmed" in warning for warning in result["warnings"])
            return
        # breadth 80 (w .45) + index 74 (w .35) + limit 75 (w .20) = 76.9
        assert result["score"] == 76.9
        assert result["level"] == "constructive"
        assert result["signal"] == "green"
        assert result["multiplier"] == round(0.8 + 76.9 / 100 * 0.4, 3)

    @pytest.mark.parametrize(
        ("trade_date", "indices", "score", "multiplier", "warning"),
        [
            ("2026-12-10", [{"change_pct": 0.0}], 50.0, 1.0, "using index-only sentiment"),
            ("2026-12-10", [], None, 1.0, "A-share breadth excluded"),
            ("2026-12-11", [], 95.0, 1.18, "using breadth-only sentiment"),
            ("2026-12-11", {"error": "provider unavailable"}, 95.0, 1.18, "using breadth-only sentiment"),
            ("2026-12-11", [{"error": "provider unavailable"}], 95.0, 1.18, "using breadth-only sentiment"),
        ],
    )
    def test_a_share_screener_cli_scores_available_confirmed_data(
        self, monkeypatch, capsys, trade_date, indices, score, multiplier, warning
    ):
        import sys

        monkeypatch.setattr(
            "trading_calendar.market_phase",
            lambda market: {"date": "2026-12-11", "phase": "afternoon", "trading_day_reason": "trading_day"},
        )
        stats = {
            "trade_date": trade_date,
            "up_count": 190,
            "down_count": 10,
            "limit_up_count": 19,
            "limit_down_count": 1,
        }
        responses = {"market_snapshot": _snap(_snapshot()), "market_stats": stats, "market_indices": indices}
        monkeypatch.setattr(screener, "run_tool", lambda script, args, **kw: responses[args[0]])
        monkeypatch.setattr(sys, "argv", ["screener.py", "screen", "--market", "A"])
        screener.main()
        result = json.loads(capsys.readouterr().out)["market_sentiment"]
        assert result["score"] == score
        assert result["multiplier"] == multiplier
        assert any(warning in item for item in result["warnings"])

    def test_us_indices_only_when_stats_fail(self, monkeypatch):
        _, fetch = self._fetch({"error": "provider down"}, 1.0)
        monkeypatch.setattr(screener, "_fetch_json", fetch)
        result = compute_sentiment("US")
        # index-only: 50 + 1.0 * 12 = 62 → ≥ 60 is constructive
        assert result["score"] == 62.0
        assert result["level"] == "constructive"
        assert result["multiplier"] == round(0.8 + 62.0 / 100 * 0.4, 3)

    def test_us_breadth_without_limits(self, monkeypatch):
        stats = {"up_count": 3, "down_count": 0, "limit_up_count": None, "limit_down_count": None}
        _, fetch = self._fetch(stats, 1.0)
        monkeypatch.setattr(screener, "_fetch_json", fetch)
        # breadth 100 (w .45) + index 62 (w .35); no limit component, weights renormalize → 83.4
        assert compute_sentiment("US")["score"] == 83.4


class TestPeBasis:
    @pytest.mark.parametrize("l2_enabled", [False, True])
    def test_screen_preserves_pe_basis(self, monkeypatch, l2_enabled):
        snapshot = _snapshot()
        for row in snapshot:
            row["pe_basis"] = "dynamic"
        _patch_screen(monkeypatch)
        monkeypatch.setattr(screener, "fetch_snapshot", lambda *a: _snap(snapshot))
        monkeypatch.setattr(screener, "_enrich_one", lambda symbol, market, **kwargs: {})
        result = screen("A", 20, {"l2": l2_enabled})
        assert [candidate["pe_basis"] for candidate in result["candidates"]] == ["dynamic"] * 3


class TestScreenNoL2Regression:
    def test_output_shape_and_sorting_unchanged(self, monkeypatch):
        _patch_screen(monkeypatch)
        result = screen("A", 20, None)
        assert result["l2_enabled"] is False
        assert result["market_sentiment"]["multiplier"] == 1.0
        candidates = result["candidates"]
        assert [c["symbol"] for c in candidates] == ["AAA", "BBB", "CCC"]
        for c in candidates:
            assert set(c["scores"]) == {"value", "momentum", "liquidity", "composite", "final"}
            assert "enriched" not in c
        assert candidates[0]["scores"]["composite"] == 100.0
        assert candidates[1]["scores"]["composite"] == 48.1
        assert candidates[2]["scores"]["composite"] == 0.0
        # multiplier 1.0 → final equals composite
        for c in candidates:
            assert c["scores"]["final"] == c["scores"]["composite"]

    def test_sentiment_multiplier_applied_to_final(self, monkeypatch):
        _patch_screen(monkeypatch, multiplier=1.2)
        result = screen("A", 20, None)
        candidates = result["candidates"]
        assert candidates[0]["scores"]["final"] == 120.0
        assert candidates[1]["scores"]["final"] == 57.7
        # composite untouched by the multiplier
        assert candidates[0]["scores"]["composite"] == 100.0

    def test_config_sort_by_still_applies_without_l2(self, monkeypatch):
        _patch_screen(monkeypatch)
        result = screen("A", 20, {"sort_by": "value_score", "sort_order": "asc"})
        assert [c["symbol"] for c in result["candidates"]] == ["CCC", "BBB", "AAA"]


class TestScreenSnapshotErrors:
    def test_fetch_failure_returns_error(self, monkeypatch):
        _patch_screen(monkeypatch)
        monkeypatch.setattr(screener, "fetch_snapshot", lambda *a: _snap(None))
        result = screen("A", 20, None)
        assert result == {"error": "failed to fetch market snapshot", "market": "A"}

    def test_error_dict_passthrough(self, monkeypatch):
        _patch_screen(monkeypatch)
        monkeypatch.setattr(screener, "fetch_snapshot", lambda *a: _snap({"error": "provider down"}))
        assert screen("US", 20, None) == {"error": "provider down", "market": "US"}


_L2_ENRICH = {
    "AAA": {
        "ret_20d": 10.0,
        "ret_60d": 20.0,
        "high_250_proximity": 0.95,
        "vol20": 0.2,
        "roe": 20.0,
        "gross_margin": 40.0,
        "net_margin": 15.0,
        "revenue_yoy": 30.0,
        "net_income_yoy": 25.0,
        "main_net_5d": 1e8,
    },
    "BBB": {
        "ret_20d": 5.0,
        "ret_60d": 10.0,
        "high_250_proximity": 0.85,
        "vol20": 0.3,
        "roe": 10.0,
        "gross_margin": 30.0,
        "net_margin": 10.0,
        "revenue_yoy": 10.0,
        "net_income_yoy": 5.0,
        "main_net_5d": 0.0,
    },
    "CCC": {},
}


class TestScreenL2:
    def _run(self, monkeypatch, enrich=None, config=None, l2=False, multiplier=1.0):
        _patch_screen(monkeypatch, multiplier=multiplier)
        data = _L2_ENRICH if enrich is None else enrich
        monkeypatch.setattr(screener, "_enrich_one", lambda symbol, market, **kwargs: dict(data.get(symbol, {})))
        return screen("A", 20, config, l2=l2)

    def test_factor_scores_and_final(self, monkeypatch):
        result = self._run(monkeypatch, config={"l2": True})
        assert result["l2_enabled"] is True
        candidates = result["candidates"]
        assert [c["symbol"] for c in candidates] == ["AAA", "BBB", "CCC"]
        assert [c["rank"] for c in candidates] == [1, 2, 3]

        aaa, bbb, ccc = candidates
        assert aaa["enriched"] is True
        assert ccc["enriched"] is False

        # AAA wins every cross-sectional factor
        assert aaa["scores"]["quality"] == 100.0
        assert aaa["scores"]["growth"] == 100.0
        assert aaa["scores"]["moneyflow"] == 100.0
        assert aaa["scores"]["low_volatility"] == 100.0
        assert bbb["scores"]["quality"] == 0.0
        assert bbb["scores"]["growth"] == 0.0
        assert bbb["scores"]["moneyflow"] == 0.0
        assert bbb["scores"]["low_volatility"] == 0.0

        # momentum key keeps the L1 value
        assert aaa["scores"]["momentum"] == 100.0
        assert bbb["scores"]["momentum"] == 38.6

        # composite_l2: AAA = 100 (all groups max); BBB = 0.15*50 + 0.10*55 = 13.0
        assert aaa["scores"]["final"] == 100.0
        assert bbb["scores"]["final"] == 13.0
        # CCC: only value/liquidity groups, all zero
        assert ccc["scores"]["final"] == 0.0

        # CCC has no L2 data → no factor keys at all
        for key in ("quality", "growth", "moneyflow", "low_volatility"):
            assert key not in ccc["scores"]

    def test_cli_flag_enables_l2(self, monkeypatch):
        result = self._run(monkeypatch, l2=True)
        assert result["l2_enabled"] is True
        assert result["candidates"][0]["scores"]["quality"] == 100.0

    def test_final_uses_composite_l2_times_multiplier(self, monkeypatch):
        result = self._run(monkeypatch, config={"l2": True}, multiplier=1.2)
        candidates = result["candidates"]
        assert candidates[0]["scores"]["final"] == 120.0
        assert candidates[1]["scores"]["final"] == 15.6

    def test_weight_renormalization_when_factors_missing(self, monkeypatch):
        # No enrichment data at all → only value/liquidity groups (momentum no longer falls back to L1)
        result = self._run(monkeypatch, config={"l2": True}, enrich={})
        candidates = result["candidates"]
        assert all(c["enriched"] is False for c in candidates)
        assert all("growth" not in c["scores"] for c in candidates)
        # renormalized over weights 0.15 + 0.10 = 0.25
        # AAA: (15 + 10) / 0.25 = 100; BBB: (7.5 + 5.5) / 0.25 = 52.0
        assert candidates[0]["scores"]["final"] == 100.0
        assert candidates[1]["scores"]["final"] == 52.0

    def test_candidate_missing_momentum_drops_group(self, monkeypatch):
        # CCC has quality data but no kline factors → momentum group absent for CCC only;
        # its composite renormalizes over value (0) + liquidity (0) + quality (50).
        enrich = dict(_L2_ENRICH, CCC={"roe": 15.0})
        result = self._run(monkeypatch, config={"l2": True}, enrich=enrich)
        candidates = {c["symbol"]: c for c in result["candidates"]}
        ccc = candidates["CCC"]
        assert ccc["scores"]["quality"] == 50.0
        assert ccc["scores"]["momentum"] == 0.0  # L1 value kept in scores, but not in composite
        # (0.20 * 50) / (0.15 + 0.10 + 0.20) = 22.2
        assert ccc["scores"]["final"] == 22.2
        for key in ("growth", "moneyflow", "low_volatility"):
            assert key not in ccc["scores"]
        # CCC (22.2) outranks BBB (13.0)
        assert [c["symbol"] for c in result["candidates"]] == ["AAA", "CCC", "BBB"]

    def test_sort_by_config_ignored_with_l2(self, monkeypatch):
        result = self._run(monkeypatch, config={"l2": True, "sort_by": "value_score", "sort_order": "asc"})
        assert [c["symbol"] for c in result["candidates"]] == ["AAA", "BBB", "CCC"]


class TestNonFiniteSanitization:
    """An all-empty factor column min-maxes to NaN; NaN/±inf must become None —
    json.dumps would otherwise emit bare NaN/Infinity tokens that strict JSON
    parsers in the host adapters reject."""

    @pytest.mark.parametrize("missing_turnover", [None, float("inf")])
    def test_missing_factor_leg_preserves_remaining_usable_scores(self, monkeypatch, missing_turnover):
        snapshot = _snapshot()
        for row in snapshot:
            row["turnover"] = missing_turnover
        monkeypatch.setattr(screener, "fetch_snapshot", lambda *a: _snap(snapshot))
        monkeypatch.setattr(screener, "compute_sentiment", lambda market: _neutral_sentiment())
        result = screen("A", 20, None)
        assert result["returned_count"] == 3
        for c in result["candidates"]:
            for value in c["scores"].values():
                assert value is None or (isinstance(value, (int, float)) and np.isfinite(value))
            assert c["scores"]["liquidity"] == {"AAA": 100, "BBB": 50, "CCC": 0}[c["symbol"]]
            assert c["scores"]["composite"] is not None
            assert c["scores"]["final"] is not None
        # the whole payload must be strict-JSON serializable (allow_nan=False)
        json.dumps(result, allow_nan=False)

    def test_finite_scores_unchanged(self, monkeypatch):
        _patch_screen(monkeypatch)
        result = screen("A", 20, None)
        assert result["candidates"][0]["scores"]["composite"] == 100.0
        assert all(v is not None for c in result["candidates"] for v in c["scores"].values())

    def test_l2_path_with_sanitized_scores(self, monkeypatch):
        snapshot = _snapshot()
        for row in snapshot:
            row["turnover"] = None
        monkeypatch.setattr(screener, "fetch_snapshot", lambda *a: _snap(snapshot))
        monkeypatch.setattr(screener, "compute_sentiment", lambda market: _neutral_sentiment())
        monkeypatch.setattr(screener, "_enrich_one", lambda symbol, market, **kwargs: {})
        result = screen("A", 20, None, l2=True)
        # L2 rewrites final from the (coerced) numeric components — no NaN, no crash
        for c in result["candidates"]:
            assert isinstance(c["scores"]["final"], (int, float))
        json.dumps(result, allow_nan=False)


def test_dividend_filter_and_factor_are_opt_in(monkeypatch):
    raw = [
        {
            "symbol": "600519",
            "pe": 10,
            "pb": 2,
            "market_cap": 1e10,
            "turnover_rate": 1,
            "change_pct": 0,
            "volume_ratio": 1,
        },
        {
            "symbol": "000001",
            "pe": 10,
            "pb": 2,
            "market_cap": 1e10,
            "turnover_rate": 1,
            "change_pct": 0,
            "volume_ratio": 1,
        },
    ]
    monkeypatch.setattr(screener, "fetch_snapshot", lambda *a: _snap(raw))
    monkeypatch.setattr(screener, "compute_sentiment", lambda *a, **k: {"multiplier": 1})
    monkeypatch.setattr(
        "value_data.dividend_ranking",
        lambda **k: {
            "report_date": "2025-12-31",
            "items": [{"symbol": "600519", "dividend_yield": 2}, {"symbol": "000001", "dividend_yield": 5}],
        },
    )
    result = screen("A", 20, {"filters": {"dividend_yield_min": 3}})
    assert [r["symbol"] for r in result["candidates"]] == ["000001"]
    assert result["candidates"][0]["dividend_yield"] == 5
    assert "dividend" in result["candidates"][0]["scores"]


def test_requested_dividend_filter_does_not_silently_skip_missing_source(monkeypatch):
    monkeypatch.setattr(screener, "fetch_snapshot", lambda *a: _snap([{"symbol": "600519", "pe": 10}]))
    monkeypatch.setattr(screener, "compute_sentiment", lambda *a, **k: {"multiplier": 1})

    def fail(**_):
        raise ValueError("down")

    monkeypatch.setattr("value_data.dividend_ranking", fail)
    assert "error" in screen("A", 20, {"filters": {"dividend_yield_min": 3}})


@pytest.mark.parametrize("threshold", ["3%", None, float("nan"), True])
def test_invalid_dividend_threshold_fails_before_network(monkeypatch, threshold):
    from unittest.mock import MagicMock

    snapshot = MagicMock(return_value=_snap([{"symbol": "600519", "pe": 10, "pb": 2, "market_cap": 1e10}]))
    monkeypatch.setattr(screener, "fetch_snapshot", snapshot)
    monkeypatch.setattr(screener, "compute_sentiment", lambda *a, **k: {"multiplier": 1})
    monkeypatch.setattr(
        "value_data.dividend_ranking",
        lambda **k: {"report_date": "2025-12-31", "items": [{"symbol": "600519", "dividend_yield": 5}]},
    )
    result = screen("A", 20, {"filters": {"dividend_yield_min": threshold}})
    assert "error" in result
    snapshot.assert_not_called()


def test_hk_dividend_factor_normalizes_hk_symbols_and_preserves_basis(monkeypatch):
    raw = [
        {
            "symbol": "0005.HK",
            "pe": 10,
            "pb": 2,
            "market_cap": 1e10,
            "turnover_rate": 1,
            "change_pct": 0,
            "volume_ratio": 1,
        }
    ]
    raw.append(raw[0] | {"symbol": "00700.HK", "dividend_yield": 6})
    monkeypatch.setattr(screener, "fetch_snapshot", lambda *a: _snap(raw))
    monkeypatch.setattr(screener, "compute_sentiment", lambda *a, **k: {"multiplier": 1})
    calls = []

    def ranking(**kwargs):
        calls.append(kwargs)
        return {
            "report_date": "2025-12-31",
            "yield_basis": "HKEX fiscal-year ratio",
            "items": [{"symbol": "00005.HK", "dividend_yield": 5}],
        }

    monkeypatch.setattr("value_data.dividend_ranking", ranking)
    result = screen("HK", 20, {"filters": {"dividend_yield_min": 3}})
    assert [(r["symbol"], r["dividend_yield"]) for r in result["candidates"]] == [("0005.HK", 5)]
    assert result["dividend_factor"]["yield_basis"] == "HKEX fiscal-year ratio"
    assert calls[0]["market"] == "HK"


@pytest.mark.parametrize("report_date", ["", "2025-12-31"])
def test_hk_dividend_filter_falls_back_to_current_quote_only_without_report_date(monkeypatch, report_date):
    from unittest.mock import MagicMock

    raw = [
        {"symbol": "00700.HK", "price": 300, "pe": 12, "pb": 2, "market_cap": 1e10},
        {"symbol": "00005.HK", "price": 60, "pe": 10, "pb": 1, "market_cap": 1e10},
        {"symbol": "00001.HK", "price": 60, "pe": 10, "pb": 1, "market_cap": 1e10},
    ]
    monkeypatch.setattr(screener, "fetch_snapshot", lambda *a: _snap(raw))
    monkeypatch.setattr(screener, "compute_sentiment", lambda *a: {"multiplier": 1})
    monkeypatch.setattr("value_data.dividend_ranking", MagicMock(side_effect=ValueError("feed unavailable")))

    def quote(code, price, yield_pct):
        fields = [""] * 60
        fields[2], fields[3], fields[47] = code, price, yield_pct
        return f'v_hk{code}="{"~".join(fields)}";'

    payload = (quote("00700", "300", "1.24") + "\n" + quote("00005", "60", "4.85")).encode("gbk")
    get = MagicMock(return_value=MagicMock(content=payload))
    monkeypatch.setattr("requests.get", get)
    config = {"filters": {"pe_max": 20, "pb_max": 3, "dividend_yield_min": 3}, "dividend_report_date": report_date}
    result = screen("HK", 20, config)
    if report_date:
        assert "error" in result
        get.assert_not_called()
    else:
        assert [(r["symbol"], r["dividend_yield"]) for r in result["candidates"]] == [("00005.HK", 4.85)]
        assert result["dividend_factor"]["report_date"] is None
        assert result["dividend_factor"]["source"] == "Tencent"


@pytest.mark.parametrize(("eligible", "expected"), [(True, "00700.HK"), (False, "00005.HK")])
def test_hk_screener_filters_by_southbound_buy_eligibility(monkeypatch, eligible, expected):
    raw = [
        {"symbol": "00700.HK", "price": 300, "pe": 12, "pb": 2, "market_cap": 1e10},
        {"symbol": "00005.HK", "price": 60, "pe": 10, "pb": 1, "market_cap": 1e10},
    ]
    monkeypatch.setattr(screener, "fetch_snapshot", lambda *a: _snap(raw))
    monkeypatch.setattr(screener, "compute_sentiment", lambda *a: {"multiplier": 1})
    monkeypatch.setattr("value_data.hk_stock_connect", lambda: {"00700"}, raising=False)
    result = screen("HK", 20, {"filters": {"stock_connect": eligible}})
    assert [r["symbol"] for r in result["candidates"]] == [expected]
    assert result["filters_applied"]["stock_connect"] is eligible


def test_hk_screener_does_not_treat_unavailable_membership_as_ineligible(monkeypatch):
    from unittest.mock import MagicMock

    raw = [{"symbol": "00700.HK", "price": 300, "pe": 12, "pb": 2, "market_cap": 1e10}]
    monkeypatch.setattr(screener, "fetch_snapshot", lambda *a: _snap(raw))
    monkeypatch.setattr(screener, "compute_sentiment", lambda *a: {"multiplier": 1})
    monkeypatch.setattr("value_data.hk_stock_connect", MagicMock(side_effect=ValueError("down")), raising=False)
    assert "stock_connect data unavailable" in screen("HK", 20, {"filters": {"stock_connect": False}})["error"]


def test_hk_snapshot_yield_is_opt_in_and_labels_its_source(monkeypatch):
    from unittest.mock import MagicMock

    raw = [{"symbol": "00005.HK", "price": 60, "pe": 10, "pb": 1, "market_cap": 1e10, "dividend_yield": 4.55}]
    monkeypatch.setattr(screener, "fetch_snapshot", lambda *a: _snap(raw) | {"source": "TradingView"})
    monkeypatch.setattr(screener, "compute_sentiment", lambda *a: {"multiplier": 1})
    ranking = MagicMock(side_effect=ValueError("annual feed unavailable"))
    monkeypatch.setattr("value_data.dividend_ranking", ranking)
    quote = MagicMock(side_effect=AssertionError("the snapshot already has yields"))
    monkeypatch.setattr("_stock_quotes.hk_quote_factors", quote)

    candidate = screen("HK", 20, None)["candidates"][0]
    assert "dividend_yield" not in candidate and "dividend" not in candidate["scores"]
    ranking.assert_not_called()

    result = screen("HK", 20, {"sort_by": "dividend_yield"})
    assert result["candidates"][0]["dividend_yield"] == 4.55
    assert result["dividend_factor"]["source"] == "TradingView"
    assert result["snapshot_source"] == "TradingView"
    assert any("may omit HKEX listings" in warning for warning in result["warnings"])
    quote.assert_not_called()


def test_hk_dividend_filter_retains_successful_tencent_batches(monkeypatch):
    from unittest.mock import MagicMock

    import requests

    rows = [{"symbol": f"{code:05d}.HK", "price": 20, "pe": 10, "pb": 1, "market_cap": 1e10} for code in range(1, 62)]
    monkeypatch.setattr(screener, "fetch_snapshot", lambda *a: _snap(rows) | {"source": "TradingView"})
    monkeypatch.setattr(screener, "compute_sentiment", lambda *a: {"multiplier": 1})
    monkeypatch.setattr("value_data.dividend_ranking", MagicMock(side_effect=ValueError("annual feed unavailable")))
    fields = [""] * 60
    fields[2], fields[3], fields[47] = "00061", "20", "4.8"
    payload = f'v_hk00061="{"~".join(fields)}";'.encode("gbk")

    def get(url, timeout):
        if url.endswith("=hk00061"):
            return MagicMock(content=payload)
        raise requests.Timeout("first batch failed")

    monkeypatch.setattr("requests.get", get)
    result = screen("HK", 20, {"filters": {"dividend_yield_min": 3}})
    assert [(r["symbol"], r["dividend_yield"]) for r in result["candidates"]] == [("00061.HK", 4.8)]
    factor = result["dividend_factor"]
    assert (factor["source"], factor["candidate_count"], factor["known_yield_count"]) == ("Tencent", 61, 1)
    assert "60 quotes (Timeout)" in factor["warning"]


@pytest.mark.parametrize("valuation_threshold", [{}, {"pe_max": 20}])
def test_hk_combined_valuation_and_dividend_filters_reuse_tencent_quotes(monkeypatch, valuation_threshold):
    from unittest.mock import MagicMock

    import requests

    raw = [{"symbol": "00061.HK", "price": 20, "pe": None, "pb": 1, "market_cap": 1e10}]
    monkeypatch.setattr(screener, "fetch_snapshot", lambda *a: _snap(raw) | {"source": "TradingView"})
    monkeypatch.setattr(screener, "compute_sentiment", lambda *a: {"multiplier": 1})
    monkeypatch.setattr("value_data.dividend_ranking", MagicMock(side_effect=ValueError("annual feed unavailable")))
    fields = [""] * 60
    fields[2], fields[3], fields[47], fields[57], fields[58] = "00061", "20", "4.8", "12", "2"
    payload = f'v_hk00061="{"~".join(fields)}";'.encode("gbk")
    get = MagicMock(side_effect=[MagicMock(content=payload), requests.Timeout("duplicate request failed")])
    monkeypatch.setattr("requests.get", get)

    result = screen("HK", 20, {"filters": {"dividend_yield_min": 3} | valuation_threshold})
    assert [(r["symbol"], r["pe"], r["dividend_yield"]) for r in result["candidates"]] == [("00061.HK", 12, 4.8)]
    assert result["dividend_factor"]["source"] == "Tencent"
    get.assert_called_once_with("https://qt.gtimg.cn/q=hk00061", timeout=10)


def test_hk_dividend_filter_switches_to_one_quote_source_with_better_coverage(monkeypatch):
    from unittest.mock import MagicMock

    raw = [
        {"symbol": "00700.HK", "price": 300, "pe": 12, "pb": 2, "market_cap": 1e10, "dividend_yield": 2},
        {"symbol": "00005.HK", "price": 60, "pe": 10, "pb": 1, "market_cap": 1e10},
    ]
    monkeypatch.setattr(screener, "fetch_snapshot", lambda *a: _snap(raw) | {"source": "TradingView"})
    monkeypatch.setattr(screener, "compute_sentiment", lambda *a: {"multiplier": 1})
    monkeypatch.setattr("value_data.dividend_ranking", MagicMock(side_effect=ValueError("annual feed unavailable")))
    quote = MagicMock(return_value=({"00700.HK": {"dividend_yield": 4}, "00005.HK": {"dividend_yield": 4.8}}, []))
    monkeypatch.setattr("_stock_quotes.hk_quote_factors", quote)

    result = screen("HK", 20, {"filters": {"dividend_yield_min": 3}})

    assert {r["symbol"]: r["dividend_yield"] for r in result["candidates"]} == {"00700.HK": 4, "00005.HK": 4.8}
    assert result["dividend_factor"]["source"] == "Tencent"
    quote.assert_called_once_with(["00700.HK", "00005.HK"])


@pytest.mark.parametrize(
    ("source", "quote_yields"),
    [("TradingView", None), ("TradingView", {"00005.HK": 4.8, "00001.HK": 4}), ("Tencent", None)],
)
def test_hk_dividend_filter_retains_snapshot_yields_when_tencent_cannot_preserve_coverage(
    monkeypatch, source, quote_yields
):
    from unittest.mock import MagicMock

    raw = [
        {"symbol": symbol, "pe": 10, "pb": 1, "market_cap": 1e10, "dividend_yield": yield_pct}
        for symbol, yield_pct in [("00700.HK", 4.55), ("00005.HK", None), ("00001.HK", None)]
    ]
    monkeypatch.setattr(screener, "fetch_snapshot", lambda *a: _snap(raw) | {"source": source})
    monkeypatch.setattr(screener, "compute_sentiment", lambda *a: {"multiplier": 1})
    monkeypatch.setattr("value_data.dividend_ranking", MagicMock(side_effect=ValueError("annual feed unavailable")))
    quote = MagicMock(
        return_value=({symbol: {"dividend_yield": value} for symbol, value in (quote_yields or {}).items()}, []),
        side_effect=ValueError("Tencent unavailable") if quote_yields is None else None,
    )
    monkeypatch.setattr("_stock_quotes.hk_quote_factors", quote)

    result = screen("HK", 20, {"filters": {"dividend_yield_min": 3}})

    assert [(r["symbol"], r["dividend_yield"]) for r in result["candidates"]] == [("00700.HK", 4.55)]
    assert result["dividend_factor"]["source"] == source
    assert result["dividend_factor"]["candidate_count"] == 3
    assert result["dividend_factor"]["known_yield_count"] == 1
    if source == "Tencent":
        quote.assert_not_called()
    else:
        quote.assert_called_once_with(["00700.HK", "00005.HK", "00001.HK"])


@pytest.mark.parametrize("report_date", ["", "2025-12-31"])
def test_hk_dividend_coverage_only_counts_candidates_matching_other_filters(monkeypatch, report_date):
    raw = [
        {"symbol": "00700.HK", "price": 300, "pe": 40, "pb": 2, "market_cap": 1e10},
        {"symbol": "00005.HK", "price": 60, "pe": 10, "pb": 1, "market_cap": 1e10, "dividend_yield": 4.8},
    ]
    monkeypatch.setattr(screener, "fetch_snapshot", lambda *a: _snap(raw) | {"source": "TradingView"})
    monkeypatch.setattr(screener, "compute_sentiment", lambda *a: {"multiplier": 1})
    monkeypatch.setattr(
        "value_data.dividend_ranking",
        lambda **k: {"report_date": "2025-12-31", "items": [{"symbol": "00700.HK", "dividend_yield": 5}]},
    )

    result = screen("HK", 20, {"filters": {"pe_max": 20, "dividend_yield_min": 3}, "dividend_report_date": report_date})

    if report_date:
        assert result["candidates"] == []
        assert result["dividend_factor"]["report_date"] == report_date
    else:
        assert [(r["symbol"], r["dividend_yield"]) for r in result["candidates"]] == [("00005.HK", 4.8)]
        assert result["dividend_factor"]["report_date"] is None
        assert result["dividend_factor"]["source"] == "TradingView"


def test_hk_explicit_valuation_filters_complete_missing_ttm_pe_from_tencent(monkeypatch):
    from unittest.mock import MagicMock

    raw = [{"symbol": "01398.HK", "price": 6.7, "pe": None, "pb": 0.62, "market_cap": 1e12}]
    monkeypatch.setattr(screener, "fetch_snapshot", lambda *a: _snap(raw) | {"source": "TradingView"})
    monkeypatch.setattr(screener, "compute_sentiment", lambda *a: {"multiplier": 1})
    fields = [""] * 60
    fields[2], fields[3], fields[39], fields[57], fields[58] = "01398", "6.7", "0", "6.28", "0.6"
    payload = f'v_hk01398="{"~".join(fields)}";'.encode("gbk")
    get = MagicMock(return_value=MagicMock(content=payload))
    monkeypatch.setattr("requests.get", get)

    candidate = screen("HK", 20, {"filters": {"pe_max": 10, "pb_max": 1}})["candidates"][0]
    assert (candidate["symbol"], candidate["pe"], candidate["pe_basis"], candidate["pb"]) == (
        "01398.HK",
        6.28,
        "ttm",
        0.62,
    )
    get.assert_called_once_with("https://qt.gtimg.cn/q=hk01398", timeout=10)


def test_hk_valuation_fill_keeps_quotes_from_successful_batches(monkeypatch):
    from unittest.mock import MagicMock

    from requests import Timeout

    raw = [{"symbol": f"{code:05d}.HK", "price": 10, "pe": None, "pb": 1, "market_cap": 1e10} for code in range(1, 62)]
    monkeypatch.setattr(screener, "fetch_snapshot", lambda *a: _snap(raw) | {"source": "TradingView"})
    monkeypatch.setattr(screener, "compute_sentiment", lambda *a: {"multiplier": 1})
    fields = [""] * 60
    fields[2], fields[3], fields[57] = "00061", "10", "8"
    payload = f'v_hk00061="{"~".join(fields)}";'.encode("gbk")

    def get(url, **kwargs):
        if url.endswith("q=hk00061"):
            return MagicMock(content=payload)
        assert len(url.split("q=")[1].split(",")) == 60
        raise Timeout("first batch timed out")

    monkeypatch.setattr("requests.get", get)
    result = screen("HK", 20, {"filters": {"pe_max": 10}})

    assert [(row["symbol"], row["pe"]) for row in result["candidates"]] == [("00061.HK", 8)]
    assert "Tencent valuation batch failed for 60 quotes (Timeout); missing PE/PB remain unknown" in result["warnings"]


def test_l2_coverage_exposes_missing_groups_and_actual_weights(monkeypatch):
    _patch_screen(monkeypatch)
    monkeypatch.setattr(screener, "_enrich_one", lambda symbol, market, **kwargs: {})
    result = screen("A", 20, None, l2=True)
    candidate = result["candidates"][0]
    coverage = candidate["factor_coverage"]
    assert coverage["available"] == ["value", "liquidity"]
    assert set(coverage["missing"]) == {"quality", "growth", "momentum", "moneyflow", "low_volatility"}
    assert coverage["ratio"] == 0.25
    assert coverage["effective_weights"] == {"value": 0.6, "liquidity": 0.4}
    assert candidate["scores"]["final"] == 100


def test_l2_missing_financials_do_not_receive_constant_quality_score(monkeypatch, make_kline_data):
    _patch_screen(monkeypatch)
    kline = make_kline_data(n=2)

    def fetch(args, **kwargs):
        if args[0] == "kline":
            return kline
        if args[0] == "fundamental_context" and args[1] == "AAA":
            return {"profitability": {"roe": 0.15}}
        return {"error": "unavailable"}

    monkeypatch.setattr(screener, "_fetch_json", fetch)
    candidates = {c["symbol"]: c for c in screen("A", 20, None, l2=True)["candidates"]}
    assert candidates["AAA"]["scores"]["quality"] == 50.0
    bbb = candidates["BBB"]
    assert "quality" not in bbb["scores"]
    assert "quality" in bbb["factor_coverage"]["missing"]
    assert bbb["factor_coverage"]["available"] == ["value", "liquidity", "momentum"]
    assert bbb["factor_coverage"]["ratio"] == 0.45


def test_no_factor_data_is_unknown_instead_of_zero_score(monkeypatch):
    _patch_screen(monkeypatch)
    monkeypatch.setattr(screener, "fetch_snapshot", lambda *a: _snap([{"symbol": "TEST", "price": 10}]))
    for l2 in (False, True):
        monkeypatch.setattr(screener, "_enrich_one", lambda symbol, market, **kwargs: {})
        candidate = screen("A", 20, None, l2=l2)["candidates"][0]
        assert candidate["scores"]["value"] is None
        assert candidate["scores"]["final"] is None
        assert candidate["factor_coverage"]["available"] == []
        assert candidate["factor_coverage"]["effective_weights"] == {}


def test_l2_fetch_can_finish_after_old_thirty_second_limit(monkeypatch):
    import subprocess
    from types import SimpleNamespace

    def run(command, **kwargs):
        if kwargs["timeout"] < 90:
            raise subprocess.TimeoutExpired(command, kwargs["timeout"])
        return SimpleNamespace(returncode=0, stdout='{"roe":0.2}')

    monkeypatch.setattr("tools._subproc.subprocess.run", run)
    assert screener._fetch_json(["financials", "AAPL"]) == {"roe": 0.2}


def test_l2_final_is_explainable_from_returned_effective_scores(monkeypatch):
    _patch_screen(monkeypatch)
    monkeypatch.setattr(
        screener, "_enrich_one", lambda symbol, market, **kwargs: {"ret_20d": 0 if symbol == "AAA" else 20}
    )
    result = screen("A", 20, None, l2=True)
    for candidate in result["candidates"]:
        coverage = candidate["factor_coverage"]
        scores = coverage["effective_scores"]
        weights = coverage["effective_weights"]
        assert scores.keys() == weights.keys()
        reconstructed = (
            sum(scores[group] * weights[group] for group in scores) * result["market_sentiment"]["multiplier"]
        )
        assert round(reconstructed, 1) == candidate["scores"]["final"]
    aaa = next(c for c in result["candidates"] if c["symbol"] == "AAA")
    assert aaa["factor_coverage"]["effective_scores"]["momentum"] == 0
    assert aaa["scores"]["momentum"] == 100  # L1 reference is kept for compatibility


@pytest.mark.parametrize("top", [-1, 0, True, 1.5])
def test_invalid_top_fails_before_collecting(monkeypatch, top):
    from tools import screener

    monkeypatch.setattr(screener, "fetch_snapshot", lambda *a, **kw: pytest.fail("invalid top reached data source"))
    assert "error" in screener.screen("A", top, None, l2=True)


def test_l1_missing_factors_do_not_count_as_zero_before_ranking(monkeypatch):
    from tools import screener

    monkeypatch.setattr(
        screener,
        "fetch_snapshot",
        lambda *a: _snap(
            [
                {"symbol": "AAA", "price": 10, "change_pct": 1, "turnover": 1000},
                {"symbol": "BBB", "price": 10, "change_pct": 5, "turnover": 5000},
            ]
        ),
    )
    monkeypatch.setattr(screener, "compute_sentiment", lambda *a: {"multiplier": 1})
    result = screener.screen("US", 1, None)
    best = result["candidates"][0]
    assert best["symbol"] == "BBB"
    assert best["scores"]["composite"] == 100
    assert best["scores"]["final"] == 100
    assert best["scores"]["value"] is None
    assert best["factor_coverage"]["effective_weights"] == {"momentum": 0.5, "liquidity": 0.5}


@pytest.mark.parametrize(
    ("bars", "samples", "has_vol20"), [(0, 0, False), (1, 0, False), (2, 1, False), (20, 19, False), (21, 20, True)]
)
def test_vol20_requires_exactly_twenty_daily_returns(monkeypatch, make_kline_data, bars, samples, has_vol20):
    kline = make_kline_data(n=bars) if bars else []
    monkeypatch.setattr(
        screener,
        "_fetch_json",
        lambda args, **kwargs: kline if args[0] == "kline" else {"error": "unavailable"},
    )
    result = screener._enrich_one("AAA", "A")
    assert result["vol20_samples"] == samples
    assert ("vol20" in result) is has_vol20


def test_vol20_ignores_non_finite_returns(monkeypatch, make_kline_data):
    kline = make_kline_data(22)
    kline[10]["close"] = float("inf")
    monkeypatch.setattr(
        screener,
        "_fetch_json",
        lambda args, **kwargs: kline if args[0] == "kline" else {"error": "unavailable"},
    )
    import math

    result = screener._enrich_one("AAA", "A")
    assert result["vol20_samples"] == 20
    assert math.isfinite(result["vol20"])


def test_vol20_excludes_invalid_close_before_return_calculation(monkeypatch, make_kline_data):
    kline = make_kline_data(22)
    for i, row in enumerate(kline):
        row["close"] = 100 + i
    kline[10]["close"] = float("inf")
    monkeypatch.setattr(
        screener,
        "_fetch_json",
        lambda args, **kwargs: kline if args[0] == "kline" else {"error": "unavailable"},
    )
    result = screener._enrich_one("AAA", "A")
    assert result["vol20_samples"] == 20
    assert result["vol20"] == pytest.approx(0.0338)


def test_fetch_failure_does_not_mark_candidates_enriched(monkeypatch):
    _patch_screen(monkeypatch)
    monkeypatch.setattr(screener, "_fetch_json", lambda args, **kwargs: {"error": "offline"})
    result = screen("A", 20, {"l2": True})
    assert all(candidate["enriched"] is False for candidate in result["candidates"])


def test_empty_kline_does_not_mark_candidates_enriched(monkeypatch):
    _patch_screen(monkeypatch)
    monkeypatch.setattr(
        screener,
        "_fetch_json",
        lambda args, **kwargs: [] if args[0] == "kline" else {"error": "unavailable"},
    )

    result = screen("A", 20, {"l2": True})

    assert all(candidate["enriched"] is False for candidate in result["candidates"])
    assert all(candidate["factor_coverage"]["vol20_samples"] == 0 for candidate in result["candidates"])


def test_non_a_enrich_preserves_report_date(monkeypatch):
    def fetch(args, **kwargs):
        if args[0] == "financials":
            return {"roe": 0.2, "report_date": "2025-12-31"}
        return {"error": "unavailable"}

    monkeypatch.setattr(screener, "_fetch_json", fetch)
    result = screener._enrich_one("AAPL", "US")
    assert result["report_date"] == "2025-12-31"


def test_l2_output_exposes_vol20_sample_coverage(monkeypatch):
    _patch_screen(monkeypatch)
    monkeypatch.setattr(screener, "_enrich_one", lambda symbol, market, **kwargs: {"vol20_samples": 2})
    result = screen("A", 20, {"l2": True})
    assert [candidate["factor_coverage"]["vol20_samples"] for candidate in result["candidates"]] == [2] * 3


def test_enrich_one_preserves_profitability_report_date(monkeypatch):
    def fetch(args, **kwargs):
        if args[0] == "fundamental_context":
            return {"profitability": {"roe": 12.5, "report_date": "2025-03-31"}}
        return {"error": "unavailable"}

    monkeypatch.setattr(screener, "_fetch_json", fetch)
    result = screener._enrich_one("AAA", "A")
    assert result["roe"] == 12.5
    assert result["report_date"] == "2025-03-31"


@pytest.mark.parametrize("factor", ["roe", "gross_margin", "net_margin"])
def test_quality_factors_are_minmaxed_within_report_date_groups(factor):
    enrichments = {
        "AAA": {factor: 20, "report_date": "2024-12-31"},
        "BBB": {factor: 40, "report_date": "2024-12-31"},
        "CCC": {factor: 10, "report_date": "2025-03-31"},
        "DDD": {factor: 30, "report_date": "2025-03-31"},
        "EEE": {factor: 999, "report_date": "2025-06-30"},
        "FFF": {factor: 0},
        "GGG": {factor: 60, "report_date": None},
    }
    scores = screener._cross_sectional_scores(enrichments)
    assert {symbol: values["quality"] for symbol, values in scores.items()} == {
        "AAA": 0,
        "BBB": 100,
        "CCC": 0,
        "DDD": 100,
        "EEE": 50,
        "FFF": 0,
        "GGG": 100,
    }


def test_candidate_collects_independent_sources_concurrently(monkeypatch, make_kline_data):
    import threading

    barrier = threading.Barrier(3, timeout=2)

    def fetch(args, **kwargs):
        barrier.wait()
        if args[0] == "kline":
            return make_kline_data(80)
        if args[0] == "fundamental_context":
            return {"profitability": {"roe": 10}}
        return {"main_net_5d": 123}

    monkeypatch.setattr(screener, "_fetch_json", fetch)
    result = screener._enrich_one("600519", "A")
    assert result["roe"] == 10
    assert result["main_net_5d"] == 123
    assert result["vol20_samples"] == 20


class TestLiquidityUsesTurnover:
    """Share volume favours low-priced stocks; liquidity must rank on 成交额 (turnover)."""

    def test_turnover_not_share_volume(self, monkeypatch):
        snapshot = _snapshot()
        # AAA: cheap with huge share count; CCC: few shares but the largest money traded.
        for row, volume, turnover in zip(snapshot, [9e7, 5e5, 1e5], [9e7, 1e8, 3e8], strict=True):
            row.update(volume=volume, turnover=turnover, turnover_rate=1.0)
        monkeypatch.setattr(screener, "fetch_snapshot", lambda *a: _snap(snapshot))
        monkeypatch.setattr(screener, "compute_sentiment", lambda market: _neutral_sentiment())
        result = screen("A", 20, None)
        liq = {c["symbol"]: c["scores"]["liquidity"] for c in result["candidates"]}
        assert liq["CCC"] > liq["BBB"] > liq["AAA"]
        ccc = next(c for c in result["candidates"] if c["symbol"] == "CCC")
        assert ccc["turnover"] == 3e8
        assert "liquidity" in ccc["factor_coverage"]["available"]


def test_snapshot_request_carries_filters_and_dividends_query_only_candidates(monkeypatch):
    seen = {}

    def snapshot(market, filters):
        seen["filters"] = filters
        return _snap(_snapshot())

    def ranking(**kwargs):
        seen["codes"] = kwargs["codes"]
        return {"report_date": "2025-12-31", "items": [{"symbol": "AAA", "dividend_yield": 4}]}

    monkeypatch.setattr(screener, "fetch_snapshot", snapshot)
    monkeypatch.setattr(screener, "compute_sentiment", lambda market: _neutral_sentiment())
    monkeypatch.setattr("value_data.dividend_ranking", ranking)
    result = screen("A", 20, {"filters": {"market_cap_min": 1e10, "dividend_yield_min": 3}})
    assert seen["filters"]["market_cap_min"] == 1e10 and seen["filters"]["pe_max"] == 100
    assert seen["codes"] == [row["symbol"] for row in _snapshot()]
    assert result["total_stocks"] == 3


def test_snapshot_fetch_uses_market_snapshot_cli(monkeypatch):
    calls = []
    monkeypatch.setattr(screener, "_fetch_json", lambda args, timeout=None: calls.append(args) or {"rows": []})
    screener.fetch_snapshot("US", {"market_cap_min": 5e9})
    assert calls == [["market_snapshot", "--market", "US", "--filters", '{"market_cap_min": 5000000000.0}']]


def test_empty_server_filtered_snapshot_is_an_empty_result(monkeypatch):
    monkeypatch.setattr(screener, "fetch_snapshot", lambda *a: {"total_stocks": 5000, "rows": []})
    monkeypatch.setattr(screener, "compute_sentiment", lambda market: _neutral_sentiment())
    result = screen("A", 20, {"filters": {"pe_max": 1}})
    assert result["candidates"] == [] and result["total_stocks"] == 5000
    assert result["filters_applied"]["pe_max"] == 1


def test_truncated_snapshot_warns(monkeypatch):
    monkeypatch.setattr(screener, "fetch_snapshot", lambda *a: {**_snap(_snapshot()), "truncated": True})
    monkeypatch.setattr(screener, "compute_sentiment", lambda market: _neutral_sentiment())
    assert "raise market_cap_min" in screen("A", 20, None)["warnings"][0]
