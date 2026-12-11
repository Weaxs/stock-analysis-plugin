import json
import subprocess
import sys
from argparse import Namespace
from unittest.mock import patch

import pytest

from tools import market_review as mr
from tools.market_review import _signal_to_stance, calc_temperature, review_market


class TestCalcTemperature:
    def test_all_up_market(self):
        stats = {"up_count": 4000, "down_count": 500, "limit_up_count": 80, "limit_down_count": 5}
        indices = [{"change_pct": 2.5}, {"change_pct": 3.0}, {"change_pct": 1.8}]
        result = calc_temperature(stats, indices)
        assert result["signal"] == "green"
        assert result["score"] > 60

    def test_all_down_market(self):
        stats = {"up_count": 500, "down_count": 4000, "limit_up_count": 5, "limit_down_count": 80}
        indices = [{"change_pct": -2.5}, {"change_pct": -3.0}, {"change_pct": -1.8}]
        result = calc_temperature(stats, indices)
        assert result["signal"] == "red"
        assert result["score"] < 40

    def test_neutral_market(self):
        stats = {"up_count": 2000, "down_count": 2000, "limit_up_count": 20, "limit_down_count": 20}
        indices = [{"change_pct": 0.1}, {"change_pct": -0.1}]
        result = calc_temperature(stats, indices)
        assert result["signal"] == "yellow"
        assert 40 <= result["score"] <= 60

    def test_no_data(self):
        result = calc_temperature(None, None)
        assert result["score"] is None
        assert result["signal"] == "unknown"

    def test_only_indices(self):
        indices = [{"change_pct": 3.0}]
        result = calc_temperature(None, indices)
        assert result["score"] > 50

    def test_only_stats(self):
        stats = {"up_count": 3000, "down_count": 1000, "limit_up_count": 50, "limit_down_count": 10}
        result = calc_temperature(stats, None)
        assert result["score"] > 50

    def test_index_score_clamped(self):
        indices = [{"change_pct": 10.0}]
        result = calc_temperature(None, indices)
        assert result["score"] <= 100

    def test_index_score_clamped_negative(self):
        indices = [{"change_pct": -10.0}]
        result = calc_temperature(None, indices)
        assert result["score"] >= 0

    def test_empty_stats(self):
        stats = {"up_count": 0, "down_count": 0, "limit_up_count": 0, "limit_down_count": 0}
        indices = [{"change_pct": 1.0}]
        result = calc_temperature(stats, indices)
        assert "score" in result


class TestSignalToStance:
    def test_green(self):
        assert _signal_to_stance("green") == "offensive"

    def test_yellow(self):
        assert _signal_to_stance("yellow") == "balanced"

    def test_red(self):
        assert _signal_to_stance("red") == "defensive"

    def test_unknown(self):
        assert _signal_to_stance("unknown") is None


@pytest.fixture
def saturday_after_cn_session(monkeypatch):
    import trading_calendar

    monkeypatch.setattr(
        trading_calendar,
        "market_phase",
        lambda market: {"date": "2026-12-12", "phase": "closed", "trading_day_reason": "weekend"},
    )
    monkeypatch.setattr(
        trading_calendar,
        "is_trading_day",
        lambda market, day: {"is_trading_day": day == "2026-12-11", "reason": "trading_day"},
    )


class TestReviewMarket:
    @pytest.mark.parametrize(("trade_date", "score"), [("2026-12-11", 79.2), ("2026-12-10", 50.0), (None, 50.0)])
    def test_review_cli_uses_last_session_breadth_on_weekend(
        self, monkeypatch, capsys, saturday_after_cn_session, trade_date, score
    ):
        stats = {
            "trade_date": trade_date,
            "up_count": 190,
            "down_count": 10,
            "limit_up_count": 19,
            "limit_down_count": 1,
            "warnings": ["limit_up_samples unavailable"],
        }
        responses = {
            "market_stats": stats,
            "market_indices": [{"change_pct": 0.0, "data_as_of": "2026-12-11T15:00:00+08:00"}],
        }
        monkeypatch.setattr(mr, "_run_tool", lambda script, args, timeout: responses.get(args[0], {"ok": True}))
        monkeypatch.setattr(sys, "argv", ["market_review.py", "review", "--market", "A"])
        mr.main()
        result = json.loads(capsys.readouterr().out)
        assert result["stats"] == stats
        assert result["temperature"]["score"] == score
        assert "limit_up_samples unavailable" in result["data_quality"]["limitations"]
        assert any("index-only" in warning for warning in result["warnings"]) == (score == 50.0)
        assert not any("Index quote timestamps" in warning for warning in result["warnings"])

    @pytest.mark.parametrize(
        ("trade_date", "index_timestamp", "score", "warning"),
        [
            ("2026-12-11", "2026-12-10T15:00:00+08:00", 95.0, "does not match session"),
            ("2026-12-11", "not a timestamp", 95.0, "Index quote timestamps"),
            ("2026-12-11", None, 95.0, "Index quote timestamps"),
            ("2026-12-11", "2026-12-10T21:00:00-10:00", 79.2, None),
            (None, "2026-12-10T15:00:00+08:00", None, "does not match session"),
        ],
    )
    def test_review_cli_aligns_index_dates_in_shanghai(
        self, monkeypatch, capsys, saturday_after_cn_session, trade_date, index_timestamp, score, warning
    ):
        stats = {
            "trade_date": trade_date,
            "up_count": 190,
            "down_count": 10,
            "limit_up_count": 19,
            "limit_down_count": 1,
        }
        indices = [{"change_pct": 0.0, "data_as_of": index_timestamp}]
        responses = {"market_stats": stats, "market_indices": indices}
        monkeypatch.setattr(mr, "_run_tool", lambda script, args, timeout: responses.get(args[0], {"ok": True}))
        monkeypatch.setattr(sys, "argv", ["market_review.py", "review", "--market", "A"])
        mr.main()
        result = json.loads(capsys.readouterr().out)
        assert result["indices"] == indices  # Exclude from scoring, not from display.
        assert result["temperature"]["score"] == score
        if warning:
            assert any(warning in item for item in result["warnings"])

    def test_review_cli_uses_undated_index_when_confirmed_breadth_is_all_flat(
        self, monkeypatch, capsys, saturday_after_cn_session
    ):
        responses = {
            "market_stats": {"trade_date": "2026-12-11", "up_count": 0, "down_count": 0, "flat_count": 5400},
            "market_indices": [{"change_pct": 0.0}],
        }
        monkeypatch.setattr(mr, "_run_tool", lambda script, args, timeout: responses.get(args[0], {"ok": True}))
        monkeypatch.setattr(sys, "argv", ["market_review.py", "review", "--market", "A"])
        mr.main()
        result = json.loads(capsys.readouterr().out)
        assert result["temperature"]["score"] == 50.0
        assert any("using index-only sentiment" in warning for warning in result["warnings"])
        assert not any("using breadth-only sentiment" in warning for warning in result["warnings"])

    def test_review_cli_legacy_index_fallback_does_not_check_calendar(self, monkeypatch, capsys):
        phase = []
        monkeypatch.setattr("trading_calendar.market_phase", phase.append)
        responses = {"market_stats": {"up_count": 190, "down_count": 10}, "market_indices": [{"change_pct": 1.0}]}
        monkeypatch.setattr(mr, "_run_tool", lambda script, args, timeout: responses.get(args[0], {"ok": True}))
        monkeypatch.setattr(sys, "argv", ["market_review.py", "review", "--market", "A"])
        mr.main()
        result = json.loads(capsys.readouterr().out)
        assert result["temperature"]["score"] == 62.0
        assert any("index-only" in warning for warning in result["warnings"])
        assert not phase

    @patch("tools.market_review._run_tool")
    @pytest.mark.parametrize("failure", [None, {"error": "provider unavailable"}])
    def test_missing_market_data_has_no_temperature_or_stance(self, mock_run, failure):
        mock_run.return_value = failure
        result = review_market("A")
        assert result["temperature"] == {"score": None, "level": "unknown", "signal": "unknown"}
        assert result["strategy_stance"] is None
        assert "partial_data" in result["data_quality"]["flags"]
        assert result["warnings"]
        assert result["data_quality"]["limitations"]

    @patch("tools.market_review._run_tool")
    def test_review_date_is_market_local(self, mock_run, monkeypatch):
        from datetime import datetime, timezone

        class UtcFridayEvening(datetime):
            @classmethod
            def now(cls, tz=None):
                moment = datetime(2026, 10, 9, 20, tzinfo=timezone.utc)
                return moment.astimezone(tz) if tz else moment.replace(tzinfo=None)

        mock_run.return_value = None
        monkeypatch.setitem(mr.market_now.__globals__, "datetime", UtcFridayEvening)
        assert review_market("A")["date"] == "2026-10-10"
        assert review_market("US")["date"] == "2026-10-09"

    @patch("tools.market_review._run_tool")
    def test_a_market_structure(self, mock_run):
        mock_run.return_value = None
        result = review_market("A")
        assert result["market"] == "A"
        assert "date" in result
        assert "temperature" in result
        assert "strategy_stance" in result
        assert result["temperature"]["signal"] == "unknown"

    @patch("tools.market_review._run_tool")
    def test_hk_market(self, mock_run):
        mock_run.return_value = None
        result = review_market("HK")
        assert result["market"] == "HK"
        assert "indices" in result

    @patch("tools.market_review._run_tool")
    def test_us_market(self, mock_run):
        mock_run.return_value = None
        result = review_market("US")
        assert result["market"] == "US"

    @patch("tools.market_review._run_tool")
    def test_unknown_market(self, mock_run):
        result = review_market("XX")
        assert "error" in result

    @patch("tools.market_review._run_tool")
    def test_with_real_data(self, mock_run, saturday_after_cn_session):
        def side_effect(script, args, timeout=30):
            if "market_stats" in args:
                return {
                    "trade_date": "2026-12-11",
                    "up_count": 3000,
                    "down_count": 1500,
                    "limit_up_count": 40,
                    "limit_down_count": 8,
                }
            if "market_indices" in args:
                return [{"change_pct": 1.2}, {"change_pct": 0.8}]
            return None

        mock_run.side_effect = side_effect
        result = review_market("A")
        assert result["temperature"]["signal"] == "green"
        assert result["strategy_stance"] == "offensive"

    @patch("tools.market_review._run_tool")
    def test_market_stats_gets_snapshot_budget(self, mock_run):
        """market_stats fans out to a full-market snapshot — it must run with the
        same 240s budget screener.fetch_snapshot gives that path, or a weak network
        silently degrades the temperature to the neutral-50 fallback."""
        mock_run.return_value = None
        review_market("A")
        stats_call = [c for c in mock_run.call_args_list if c[0][1] == ["market_stats"]]
        assert len(stats_call) == 1
        assert stats_call[0][0][2] == 240  # positional timeout arg
        # the other legs keep the run_tool default
        news_call = [c for c in mock_run.call_args_list if c[0][0] == "search_intel.py"]
        assert news_call[0][0][2] == 120


class TestReviewArchive:
    def test_append_repairs_missing_final_newline(self, tmp_path):
        store = tmp_path / "reviews.jsonl"
        store.write_text('{"date":"2026-10-13"}', encoding="utf-8")
        assert mr.save_review({"date": "2026-10-14"}, store)["saved"]
        history = mr.cmd_history(Namespace(limit=10, store=str(store)))
        assert history["count"] == 2
        assert history["records"][0]["date"] == "2026-10-14"

    """The JSONL review archive: render_market_report --save writes, history reads."""

    def test_save_review_appends_jsonl(self, tmp_path):
        store = tmp_path / "reviews.jsonl"
        r1 = mr.save_review({"market": "A", "review_date": "2026-09-21", "temperature": {"score": 55}}, store)
        r2 = mr.save_review({"market": "A", "review_date": "2026-09-22", "temperature": {"score": 61}}, store)
        assert r1["saved"] is True and r2["saved"] is True
        assert r2["date"] == "2026-09-22"
        records = mr._load_records(store)
        assert [r["review_date"] for r in records] == ["2026-09-21", "2026-09-22"]
        # one JSON object per line
        lines = store.read_text(encoding="utf-8").splitlines()
        assert len(lines) == 2
        assert json.loads(lines[0])["market"] == "A"

    def test_save_review_creates_parent_dirs(self, tmp_path):
        store = tmp_path / "nested" / "dir" / "reviews.jsonl"
        result = mr.save_review({"market": "HK", "review_date": "2026-09-22"}, store)
        assert result["saved"] is True
        assert store.exists()

    def test_save_review_env_override(self, tmp_path, monkeypatch):
        monkeypatch.setenv("STOCK_REVIEW_STORE", str(tmp_path / "env.jsonl"))
        result = mr.save_review({"market": "US", "review_date": "2026-09-22"})
        assert result["saved"] is True
        assert result["date"] == "2026-09-22"
        # the store path (an absolute, OS-username-bearing path) is never echoed to stdout
        assert "store" not in result
        assert mr._load_records(tmp_path / "env.jsonl")[0]["market"] == "US"

    def test_history_missing_store_is_empty(self, tmp_path):
        result = mr.cmd_history(Namespace(limit=10, store=str(tmp_path / "nope.jsonl")))
        assert result == {"count": 0, "records": []}

    def test_history_newest_first_with_limit(self, tmp_path):
        store = tmp_path / "reviews.jsonl"
        for i in range(5):
            mr.save_review({"market": "A", "review_date": f"2026-09-1{i}"}, store)
        result = mr.cmd_history(Namespace(limit=3, store=str(store)))
        assert result["count"] == 3
        assert [r["review_date"] for r in result["records"]] == ["2026-09-14", "2026-09-13", "2026-09-12"]

    def test_history_default_limit_10(self, tmp_path):
        store = tmp_path / "reviews.jsonl"
        for i in range(15):
            mr.save_review({"market": "A", "review_date": f"2026-09-{i + 1:02d}"}, store)
        result = mr.cmd_history(Namespace(limit=10, store=str(store)))
        assert result["count"] == 10
        assert result["records"][0]["review_date"] == "2026-09-15"
        assert result["records"][-1]["review_date"] == "2026-09-06"

    def test_history_limit_zero(self, tmp_path):
        store = tmp_path / "reviews.jsonl"
        mr.save_review({"market": "A", "review_date": "2026-09-22"}, store)
        result = mr.cmd_history(Namespace(limit=0, store=str(store)))
        assert result == {"count": 0, "records": []}

    def test_history_skips_corrupt_lines(self, tmp_path):
        store = tmp_path / "reviews.jsonl"
        store.write_text(
            '{"market": "A", "review_date": "2026-09-21"}\nnot-json\n{"market": "HK", "review_date": "2026-09-22"}\n',
            encoding="utf-8",
        )
        result = mr.cmd_history(Namespace(limit=10, store=str(store)))
        assert result["count"] == 2
        assert result["records"][0]["review_date"] == "2026-09-22"

    def test_history_store_is_directory_is_clean_error(self, tmp_path):
        # read_text() on a directory raises IsADirectoryError (OSError) — must not
        # escape as a traceback (hermes _run would relay it raw into {"error": ...})
        result = mr.cmd_history(Namespace(limit=10, store=str(tmp_path)))
        assert isinstance(result, dict)
        assert "error" in result

    def test_history_store_not_utf8_is_clean_error(self, tmp_path):
        store = tmp_path / "reviews.jsonl"
        store.write_bytes(b'{"market": "A"}\n\xff\xfe invalid\n')
        result = mr.cmd_history(Namespace(limit=10, store=str(store)))
        assert isinstance(result, dict)
        assert "error" in result

    def test_history_cli_fractional_limit_returns_parameter_error(self, tmp_path):
        result = subprocess.run(
            [sys.executable, mr.__file__, "history", "--limit", "1.5", "--store", str(tmp_path / "reviews.jsonl")],
            capture_output=True,
            text=True,
            timeout=10,
        )
        assert result.returncode == 2
        assert json.loads(result.stdout) == {"error": "limit must be an integer"}

    def test_history_via_cli(self, tmp_path, capsys):
        store = tmp_path / "reviews.jsonl"
        mr.save_review({"market": "A", "review_date": "2026-09-22"}, store)
        argv = ["market_review.py", "history", "--limit", "5", "--store", str(store)]
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(sys, "argv", argv)
            mr.main()
        out = json.loads(capsys.readouterr().out)
        assert out["count"] == 1
        assert out["records"][0]["market"] == "A"


@pytest.mark.parametrize(
    "failed_index",
    [
        {"code": "sh000001", "name": "上证指数", "note": "data unavailable"},
        {"code": "sh000001", "change_pct": None},
    ],
)
def test_failed_index_rows_and_empty_sectors_are_reported_as_partial(
    monkeypatch, failed_index, saturday_after_cn_session
):
    def fetch(script, args, *a, **kw):
        if args[0] == "market_stats":
            return {"trade_date": "2026-12-11", "up_count": 90, "down_count": 10}
        if args[0] == "market_indices":
            return [failed_index]
        if args[0] == "sector_rankings":
            return []
        return {"ok": True}

    monkeypatch.setattr(mr, "_run_tool", fetch)
    result = review_market("A")
    assert result["temperature"]["score"] == 90
    assert "partial_data" in result["data_quality"]["flags"]
    assert any("indices" in warning for warning in result["warnings"])
    assert any("sectors" in warning for warning in result["warnings"])


def test_review_all_runs_markets_concurrently_in_order(monkeypatch):
    import threading

    barrier = threading.Barrier(3, timeout=5)

    def fake_review(market):
        barrier.wait()
        return {"market": market}

    monkeypatch.setattr(mr, "review_market", fake_review)
    assert mr.review_all() == [{"market": "A"}, {"market": "HK"}, {"market": "US"}]
