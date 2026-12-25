"""Tests for unified data quality helpers (Q1)."""

from tools import market_review, watchlist_context
from tools._data_quality import build_data_quality, normalize_as_of, summarize_data_quality


def test_build_data_quality_normalizes_and_derives_flags():
    dq = build_data_quality(
        as_of=" 2026-03-03T15:00:00+08:00 ",
        source=["eastmoney", "tencent", "eastmoney", " "],
        fallback_used=False,
        fallback_reason="Eastmoney timed out",
        missing=["sectors", "sectors", ""],
        comparability=["USD vs CNY", "USD vs CNY"],
        limitations=["Partial breadth"],
    )
    assert dq["as_of"] == "2026-03-03"
    assert dq["source"] == ["eastmoney", "tencent"]
    assert dq["fallback_used"] is True
    assert dq["fallback_reason"] == "Eastmoney timed out"
    assert dq["missing"] == ["sectors"]
    assert dq["comparability"] == ["USD vs CNY"]
    assert dq["limitations"] == ["Partial breadth"]
    assert dq["flags"] == ["partial_data", "fallback_used", "comparability_caveat"]


def test_normalize_as_of_collapses_same_day_timestamps_without_spurious_range():
    assert normalize_as_of("2026-03-03") == "2026-03-03"
    assert normalize_as_of("2026-03-03T15:00:00+08:00") == "2026-03-03"
    assert normalize_as_of("unknown") is None
    assert normalize_as_of("2026-99-99") is None
    a = build_data_quality(as_of="2026-03-03", source="eastmoney")
    b = build_data_quality(as_of="2026-03-03T15:00:00+08:00", source="yahoo")
    c = build_data_quality(as_of="unknown", source="backup")
    summary = summarize_data_quality([a, b, c])
    assert summary["as_of"] == "2026-03-03"
    assert "as_of_range" not in summary


def test_summarize_data_quality_aggregates_range_sources_and_flags():
    a = build_data_quality(as_of="2026-03-01", source="eastmoney", missing=["risk"])
    b = build_data_quality(
        as_of="2026-03-03T16:00:00-04:00",
        source="yahoo",
        fallback_used=True,
        fallback_reason="primary unavailable",
        comparability=["Adjusted vs unadjusted"],
    )
    summary = summarize_data_quality([a, b], comparability=["Mixed markets"])
    assert summary["as_of"] == "2026-03-03"
    assert summary["as_of_range"] == ["2026-03-01", "2026-03-03"]
    assert summary["source"] == ["eastmoney", "yahoo"]
    assert summary["fallback_used"] is True
    assert summary["fallback_reason"] == "primary unavailable"
    assert summary["missing"] == ["risk"]
    assert summary["comparability"] == ["Mixed markets", "Adjusted vs unadjusted"]


def test_market_review_emits_unified_data_quality_and_tracks_empty_sectors(monkeypatch):
    monkeypatch.setattr(market_review, "_cn_breadth_session", lambda: "2026-03-03")

    def fake_run(script, args, timeout=60):
        if script == "stock_data.py" and args[0] == "market_indices":
            return [
                {
                    "name": "上证指数",
                    "change_pct": 0.8,
                    "source": "eastmoney",
                    "data_as_of": "2026-03-03T15:00:00+08:00",
                    "fallback_used": True,
                }
            ]
        if script == "stock_data.py" and args[0] == "market_stats":
            return {
                "trade_date": "2026-03-03",
                "source": "tencent_backup",
                "fallback_used": True,
                "advancers": 3200,
                "decliners": 1800,
                "limit_up": 55,
                "limit_down": 5,
                "total_turnover_yi": 9500,
            }
        if script == "stock_data.py" and args[0] == "sector_rankings":
            return {"top": [], "bottom": []}
        if script == "search_intel.py":
            return {"results": [{"title": "news"}], "source": "tavily"}
        if script == "market_regime.py":
            return {"regime": "bull", "as_of": "2026-03-03"}
        return None

    res = market_review.review_market("A", run=fake_run)
    dq = res["data_quality"]
    assert dq["as_of"] == "2026-03-03"
    assert "eastmoney" in dq["source"]
    assert "tencent_backup" in dq["source"]
    assert dq["fallback_used"] is True
    assert "sectors" in dq["missing"]
    assert dq["limitations"] == res["warnings"]


def test_watchlist_context_no_duplicate_limitations_and_includes_market_review(monkeypatch):
    monkeypatch.setattr(
        watchlist_context,
        "analyze_watchlist",
        lambda symbols, **kw: {
            "results": {
                "600519": {
                    "quote": {
                        "name": "贵州茅台",
                        "price": 1500,
                        "source": "eastmoney",
                        "data_as_of": "2026-03-03T15:00:00+08:00",
                    },
                    "technical": {"signal_score": 70, "trend": {"overall": "bullish"}},
                    "risk": {"risk_level": "low", "veto_buy": False},
                },
                "AAPL": {
                    "quote": {
                        "name": "Apple",
                        "price": 210,
                        "source": "yahoo",
                        "fallback_used": True,
                        "fallback_reason": "primary feed down",
                        "data_as_of": "2026-03-02",
                    },
                    "technical": {"signal_score": 65, "trend": {"overall": "neutral"}},
                },
            }
        },
    )
    monkeypatch.setattr(watchlist_context, "_run_json", lambda *a, **kw: {"error": "timeout"})
    monkeypatch.setattr(
        watchlist_context,
        "review_market",
        lambda m, **kw: {
            "market": m,
            "data_quality": build_data_quality(as_of="2026-03-03", source="review_src", missing=["breadth"]),
        },
    )
    res = watchlist_context.build_context(["600519", "AAPL"], include_market_review=True)
    dq = res["data_quality"]
    assert dq["as_of"] == "2026-03-03"
    assert dq["as_of_range"] == ["2026-03-02", "2026-03-03"]
    assert dq["fallback_used"] is True
    assert dq["fallback_reason"] == "primary feed down"
    assert "risk" in dq["missing"] and "breadth" in dq["missing"]
    assert any("Mixed markets" in note for note in dq["comparability"])
    # Each symbol's anomaly warning appears exactly once in top-level limitations
    assert len(dq["limitations"]) == 2


def test_market_review_detects_legu_backup_without_explicit_flag(monkeypatch):
    monkeypatch.setattr(market_review, "_cn_breadth_session", lambda: "2026-03-03")

    def fake_run(script, args, timeout=60):
        if script == "stock_data.py" and args[0] == "market_stats":
            return {"trade_date": "2026-03-03", "source": "legu", "up_count": 3000, "down_count": 1500}
        if script == "stock_data.py" and args[0] == "market_indices":
            return [{"name": "上证指数", "change_pct": 0.5, "source": "eastmoney"}]
        if script == "stock_data.py" and args[0] == "sector_rankings":
            return {"top": [{"name": "AI"}], "bottom": [{"name": "煤炭"}]}
        if script == "search_intel.py":
            return {"results": [{"title": "news"}]}
        if script == "market_regime.py":
            return {"regime": "neutral"}
        return None

    res = market_review.review_market("A", run=fake_run)
    dq = res["data_quality"]
    assert dq["fallback_used"] is True
    assert dq["fallback_reason"] and "legu" in dq["fallback_reason"]
    assert "fallback_used" in dq["flags"]


def test_watchlist_context_respects_risk_data_complete_and_kline_source(monkeypatch):
    monkeypatch.setattr(
        watchlist_context,
        "analyze_watchlist",
        lambda symbols, **kw: {
            "results": {
                "600519": {
                    "quote": {"error": "quote down"},
                    "kline": [{"date": "2026-03-03", "close": 1500, "source": "baostock"}],
                    "technical": {"signal_score": 70, "trend": {"overall": "bullish"}},
                    "risk": {
                        "risk_level": "high",
                        "veto_buy": True,
                        "data_complete": False,
                        "warnings": ["pledge risk data unavailable or incomplete"],
                    },
                }
            }
        },
    )
    monkeypatch.setattr(watchlist_context, "_run_json", lambda *a, **kw: {"anomalies": []})
    monkeypatch.setattr(watchlist_context, "detect_anomalies", lambda *a, **kw: {"anomalies": []})

    res = watchlist_context.build_context(["600519"])
    item = res["items"][0]
    assert item["risk_level"] == "high"
    assert "pledge risk data unavailable or incomplete" in item["warnings"]
    dq = item["data_quality"]
    assert dq["source"] == "baostock"
    assert "risk" in dq["missing"]
    assert "quote" in dq["missing"]
    assert "partial_data" in dq["flags"]
    assert any("pledge risk data unavailable" in lim for lim in dq["limitations"])


def test_market_review_collects_sector_rankings_fallback_evidence(monkeypatch):
    monkeypatch.setattr(market_review, "_cn_breadth_session", lambda: "2026-03-03")

    def fake_run(script, args, timeout=60):
        if script == "stock_data.py" and args[0] == "market_stats":
            return {"trade_date": "2026-03-03", "source": "eastmoney", "up_count": 3000, "down_count": 1500}
        if script == "stock_data.py" and args[0] == "market_indices":
            return [{"name": "上证指数", "change_pct": 0.5, "source": "eastmoney"}]
        if script == "stock_data.py" and args[0] == "sector_rankings":
            return {
                "top": [
                    {
                        "name": "AI",
                        "change_pct": 3.2,
                        "source": "ths",
                        "fallback_used": True,
                        "fallback_reason": "primary source(s) eastmoney unavailable; used ths",
                    }
                ],
                "bottom": [{"name": "煤炭", "change_pct": -1.1, "source": "ths", "fallback_used": True}],
            }
        if script == "search_intel.py":
            return {"results": [{"title": "news"}]}
        if script == "market_regime.py":
            return {"regime": "neutral"}
        return None

    res = market_review.review_market("A", run=fake_run)
    dq = res["data_quality"]
    assert dq["fallback_used"] is True
    assert "ths" in dq["source"]
    assert dq["fallback_reason"] and "ths" in dq["fallback_reason"]
