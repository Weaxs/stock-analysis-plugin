"""Tests for tools/signal_tracker.py — the JSONL signal outcome store."""

import json
import subprocess
import sys
from argparse import Namespace
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from tools import signal_tracker as st


def _rec_args(store, **over):
    base = {
        "symbol": "600519",
        "direction": "buy",
        "entry_price": 10.0,
        "target_price": 12.0,
        "stop_price": 9.0,
        "horizon_days": 3,
        "source": None,
        "note": None,
        "date": "2026-09-01",
        "store": str(store),
    }
    base.update(over)
    return Namespace(**base)


def _bar(date, high, low, close):
    return {"date": date, "open": close, "high": high, "low": low, "close": close, "adjusted": "none"}


@pytest.fixture
def store(tmp_path):
    return tmp_path / "signals.jsonl"


@pytest.fixture
def mock_run_tool(monkeypatch):
    m = MagicMock()
    monkeypatch.setattr(st, "run_tool", m)
    return m


class TestRecord:
    @pytest.mark.parametrize(
        "overrides",
        [
            {"entry_price": 0},
            {"entry_price": float("nan")},
            {"target_price": -1},
            {"stop_price": float("inf")},
            {"horizon_days": 0},
            {"horizon_days": 1.5},
            {"date": "2026-02-30"},
            {"date": "2026-9-1"},
            {"direction": "hold"},
            {"source": {"bad": True}},
        ],
    )
    def test_invalid_signal_is_not_persisted(self, store, overrides):
        assert "error" in st.cmd_record(_rec_args(store, **overrides))
        assert not store.exists()

    @pytest.mark.parametrize(
        ("direction", "target_price", "stop_price"),
        [
            ("buy", 10.0, 9.0),
            ("buy", 9.0, 9.0),
            ("buy", 12.0, 10.0),
            ("buy", 12.0, 11.0),
            ("sell", 10.0, 11.0),
            ("sell", 11.0, 11.0),
            ("sell", 9.0, 10.0),
            ("sell", 9.0, 9.0),
        ],
    )
    def test_invalid_price_order_is_rejected_for_new_and_legacy_records(
        self, store, direction, target_price, stop_price
    ):
        invalid = _rec_args(store, direction=direction, target_price=target_price, stop_price=stop_price)
        assert "error" in st.cmd_record(invalid)
        assert not store.exists()

        legacy = st.cmd_record(_rec_args(store))
        legacy.update(direction=direction, target_price=target_price, stop_price=stop_price)
        store.write_text(json.dumps(legacy) + "\n", encoding="utf-8")
        original = store.read_bytes()
        assert "error" in st.cmd_record(_rec_args(store, symbol="000001"))
        assert store.read_bytes() == original

    def test_append_after_missing_final_newline(self, store):
        first = st.cmd_record(_rec_args(store))
        store.write_bytes(store.read_bytes().rstrip(b"\n"))
        second = st.cmd_record(_rec_args(store, symbol="000001"))
        summary = st.cmd_summary(Namespace(source=None, symbol=None, status="all", store=str(store)))
        assert {r["id"] for r in summary["records"]} == {first["id"], second["id"]}

    def test_record_refuses_corrupt_store(self, store):
        store.write_text('{"truncated":\n', encoding="utf-8")
        original = store.read_bytes()
        assert "error" in st.cmd_record(_rec_args(store))
        assert store.read_bytes() == original

    def test_explicit_entry_price_no_quote_call(self, store, mock_run_tool):
        rec = st.cmd_record(_rec_args(store))
        assert rec["status"] == "open"
        assert rec["outcome"] is None
        assert rec["market"] == "A"
        assert rec["entry_price"] == 10.0
        assert rec["id"].startswith("2026-09-01-600519-")
        mock_run_tool.assert_not_called()
        loaded = st._load_records(store)
        assert loaded == [rec]

    def test_entry_price_from_quote(self, store, mock_run_tool):
        mock_run_tool.return_value = {"symbol": "600519", "price": 1800.0}
        rec = st.cmd_record(_rec_args(store, entry_price=None, target_price=1900, stop_price=1700))
        assert rec["entry_price"] == 1800.0
        mock_run_tool.assert_called_once_with("stock_data.py", ["quote", "600519"])

    def test_quote_failure_is_error(self, store, mock_run_tool):
        mock_run_tool.return_value = {"error": "provider down"}
        result = st.cmd_record(_rec_args(store, entry_price=None))
        assert "error" in result
        assert not store.exists()


@pytest.fixture
def freeze_now(monkeypatch):
    """Pin datetime.now so elapsed-days and dividend lookback computations are deterministic."""

    class _FrozenDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 9, 18)

    monkeypatch.setattr(st, "datetime", _FrozenDateTime)


class TestEvaluate:
    @pytest.fixture(autouse=True)
    def _freeze_now(self, freeze_now):
        pass

    def _record(self, store, mock_run_tool, **over):
        return st.cmd_record(_rec_args(store, **over))

    def test_target_hit(self, store, mock_run_tool):
        rec = self._record(store, mock_run_tool)
        mock_run_tool.return_value = [
            _bar("2026-09-01", 10.5, 9.8, 10.2),  # record_date itself: ignored
            _bar("2026-09-02", 11.0, 10.0, 10.8),
            _bar("2026-09-03", 12.1, 10.5, 11.9),
        ]
        result = st.cmd_evaluate(Namespace(symbol=None, store=str(store)))
        assert result["closed"] == 1 and result["still_open"] == 0
        r = result["results"][0]
        assert r["id"] == rec["id"]
        assert r["outcome"] == "target_hit"
        assert r["exit_date"] == "2026-09-03"
        assert r["return_pct"] == 20.0
        saved = st._load_records(store)[0]
        assert saved["status"] == "closed"
        assert saved["exit_price"] == 12.0
        # kline fetch window includes the +40 buffer
        assert mock_run_tool.call_args[0][1] == ["kline", "600519", "--period", "daily", "--count", "43"]

    @pytest.mark.parametrize(("target", "expected"), [(12, "target_hit"), (None, "timeout_profit")])
    def test_hlc_history_without_open_does_not_require_stop(self, store, mock_run_tool, target, expected):
        self._record(store, mock_run_tool, target_price=target, stop_price=None, horizon_days=1)
        record_bar = _bar("2026-09-01", 10, 10, 10)
        record_bar.pop("open")
        bar = _bar("2026-09-02", 12.5, 9, 12.1)
        bar.pop("open")
        mock_run_tool.return_value = [record_bar, bar]

        result = st.cmd_evaluate(Namespace(symbol=None, store=str(store)))

        assert result["results"][0]["outcome"] == expected

    @pytest.mark.parametrize("bad_open", [float("inf"), 0, "bad"])
    def test_target_only_record_rejects_invalid_open(self, store, mock_run_tool, bad_open):
        self._record(store, mock_run_tool, target_price=12, stop_price=None, horizon_days=1)
        bars = [_bar("2026-09-01", 10, 10, 10), _bar("2026-09-02", 11, 9, 10)]
        bars[1]["open"] = bad_open
        mock_run_tool.return_value = bars

        result = st.cmd_evaluate(Namespace(symbol=None, store=str(store)))

        assert result["results"][0]["outcome"] == "skipped_no_data"

    def test_old_signal_window_anchored_to_record_date(self, store, mock_run_tool):
        """An open signal recorded long ago must be evaluated against bars right
        after record_date, not against the most recent bars (window anchored at
        today would miss the whole evaluation window)."""
        self._record(store, mock_run_tool, date="2026-05-21", horizon_days=5)
        mock_run_tool.return_value = [
            _bar("2026-05-21", 10, 10, 10),
            _bar("2026-05-22", 12.5, 9.9, 12.1),  # target hit the day after recording
            _bar("2026-09-17", 8.0, 7.0, 7.5),  # stale deep-loss bar must not matter
        ]
        result = st.cmd_evaluate(Namespace(symbol=None, store=str(store)))
        r = result["results"][0]
        assert r["outcome"] == "target_hit"
        assert r["exit_date"] == "2026-05-22"
        # 120 calendar days elapsed since record_date → count = 120 + 15 = 135
        assert mock_run_tool.call_args[0][1][-1] == "135"

    def test_stop_hit(self, store, mock_run_tool):
        self._record(store, mock_run_tool)
        mock_run_tool.return_value = [_bar("2026-09-01", 10, 10, 10), _bar("2026-09-02", 10.2, 8.9, 9.1)]
        result = st.cmd_evaluate(Namespace(symbol=None, store=str(store)))
        r = result["results"][0]
        assert r["outcome"] == "stop_hit"
        assert r["return_pct"] == -10.0

    def test_same_day_target_and_stop_is_conservative_stop(self, store, mock_run_tool):
        self._record(store, mock_run_tool)
        mock_run_tool.return_value = [_bar("2026-09-01", 10, 10, 10), _bar("2026-09-02", 12.5, 8.5, 11.0)]
        result = st.cmd_evaluate(Namespace(symbol=None, store=str(store)))
        assert result["results"][0]["outcome"] == "stop_hit"

    @pytest.mark.parametrize(
        ("direction", "target", "stop", "opening", "high", "low", "outcome", "exit_price", "return_pct"),
        [
            ("buy", 12, 9, 8.5, 13, 8, "stop_hit", 8.5, -15),
            ("buy", 12, 9, 12.5, 13, 8.5, "target_hit", 12, 20),
            ("sell", 9, 11, 11.5, 12, 8, "stop_hit", 11.5, -15),
            ("sell", 9, 11, 8.5, 12, 8, "target_hit", 9, 10),
        ],
    )
    def test_opening_threshold_is_settled_before_intraday_prices(
        self,
        store,
        mock_run_tool,
        direction,
        target,
        stop,
        opening,
        high,
        low,
        outcome,
        exit_price,
        return_pct,
    ):
        self._record(store, mock_run_tool, direction=direction, target_price=target, stop_price=stop)
        bar = _bar("2026-09-02", high, low, 10)
        bar["open"] = opening
        mock_run_tool.return_value = [_bar("2026-09-01", 10, 10, 10), bar]

        result = st.cmd_evaluate(Namespace(symbol=None, store=str(store)))

        assert result["results"][0]["outcome"] == outcome
        assert result["results"][0]["return_pct"] == return_pct
        assert st._load_records(store)[0]["exit_price"] == exit_price

    def test_sell_same_day_target_and_stop_is_conservative_stop(self, store, mock_run_tool):
        self._record(store, mock_run_tool, direction="sell", target_price=9, stop_price=11)
        mock_run_tool.return_value = [_bar("2026-09-01", 10, 10, 10), _bar("2026-09-02", 11.5, 8.5, 10)]
        result = st.cmd_evaluate(Namespace(symbol=None, store=str(store)))
        assert result["results"][0]["outcome"] == "stop_hit"
        assert st._load_records(store)[0]["exit_price"] == 11

    def test_timeout_profit(self, store, mock_run_tool):
        self._record(store, mock_run_tool, target_price=None, stop_price=None)
        mock_run_tool.return_value = [
            _bar("2026-09-01", 10, 10, 10),
            _bar("2026-09-02", 10.2, 9.9, 10.1),
            _bar("2026-09-03", 10.3, 10.0, 10.2),
            _bar("2026-09-04", 10.6, 10.1, 10.5),
        ]
        result = st.cmd_evaluate(Namespace(symbol=None, store=str(store)))
        r = result["results"][0]
        assert r["outcome"] == "timeout_profit"
        assert r["return_pct"] == 5.0
        assert r["exit_date"] == "2026-09-04"

    def test_timeout_loss(self, store, mock_run_tool):
        self._record(store, mock_run_tool, target_price=None, stop_price=None)
        mock_run_tool.return_value = [_bar("2026-09-01", 10, 10, 10)] + [
            _bar(f"2026-09-0{d}", 10.1, 9.4, 9.5) for d in (2, 3, 4)
        ]
        result = st.cmd_evaluate(Namespace(symbol=None, store=str(store)))
        assert result["results"][0]["outcome"] == "timeout_loss"
        assert result["results"][0]["return_pct"] == -5.0

    def test_insufficient_bars_stays_open(self, store, mock_run_tool):
        self._record(store, mock_run_tool)
        mock_run_tool.return_value = [_bar("2026-09-01", 10, 10, 10), _bar("2026-09-02", 10.5, 9.9, 10.2)]
        result = st.cmd_evaluate(Namespace(symbol=None, store=str(store)))
        assert result["closed"] == 0 and result["still_open"] == 1
        assert result["results"][0]["outcome"] == "open"
        assert st._load_records(store)[0]["status"] == "open"

    def test_kline_failure_skipped_not_error(self, store, mock_run_tool):
        self._record(store, mock_run_tool)
        mock_run_tool.return_value = {"error": "provider down"}
        result = st.cmd_evaluate(Namespace(symbol=None, store=str(store)))
        assert "error" not in result
        assert result["results"][0]["outcome"] == "skipped_no_data"
        assert st._load_records(store)[0]["status"] == "open"

    def test_duplicate_bar_dates_are_skipped(self, store, mock_run_tool):
        self._record(store, mock_run_tool)
        mock_run_tool.return_value = [
            _bar("2026-09-01", 10, 10, 10),
            _bar("2026-09-02", 12.5, 10, 12.1),
            _bar("2026-09-02", 10, 8.5, 9),
        ]
        result = st.cmd_evaluate(Namespace(symbol=None, store=str(store)))
        assert result["closed"] == 0
        assert result["results"][0]["outcome"] == "skipped_no_data"
        assert st._load_records(store)[0]["status"] == "open"

    def test_history_missing_record_date_is_not_settled(self, store, mock_run_tool):
        self._record(store, mock_run_tool, date="2020-01-01", horizon_days=1)
        mock_run_tool.return_value = [_bar("2026-09-01", 21, 19, 20)]
        result = st.cmd_evaluate(Namespace(symbol=None, store=str(store)))
        assert result["results"][0]["outcome"] == "skipped_no_data"
        assert result["closed"] == 0
        assert st._load_records(store)[0]["status"] == "open"

    @pytest.mark.parametrize("key", ["open", "high", "low", "close"])
    @pytest.mark.parametrize("bad", [None, float("nan"), float("inf"), 0, -1, "bad", True])
    def test_incomplete_price_bar_does_not_record_a_false_win(self, store, mock_run_tool, bad, key):
        self._record(store, mock_run_tool, horizon_days=1)
        bars = [_bar("2026-09-01", 10, 10, 10), _bar("2026-09-02", 12.5, 10, 12.1)]
        bars[1][key] = bad
        mock_run_tool.return_value = bars
        result = st.cmd_evaluate(Namespace(symbol=None, store=str(store)))
        assert result["closed"] == 0
        assert result["results"][0]["outcome"] == "skipped_no_data"
        assert st._load_records(store)[0]["status"] == "open"

    def test_sell_mirror(self, store, mock_run_tool):
        self._record(store, mock_run_tool, direction="sell", target_price=9.0, stop_price=11.0)
        mock_run_tool.return_value = [_bar("2026-09-01", 10, 10, 10), _bar("2026-09-02", 10.2, 8.9, 9.1)]
        result = st.cmd_evaluate(Namespace(symbol=None, store=str(store)))
        r = result["results"][0]
        assert r["outcome"] == "target_hit"
        assert r["return_pct"] == 10.0

    def test_sell_stop_hit(self, store, mock_run_tool):
        self._record(store, mock_run_tool, direction="sell", target_price=9.0, stop_price=11.0)
        mock_run_tool.return_value = [_bar("2026-09-01", 10, 10, 10), _bar("2026-09-02", 11.1, 9.9, 10.8)]
        result = st.cmd_evaluate(Namespace(symbol=None, store=str(store)))
        r = result["results"][0]
        assert r["outcome"] == "stop_hit"
        assert r["return_pct"] == -10.0

    def test_symbol_filter(self, store, mock_run_tool):
        self._record(store, mock_run_tool)
        self._record(store, mock_run_tool, symbol="000001")
        mock_run_tool.return_value = [_bar("2026-09-01", 10, 10, 10), _bar("2026-09-02", 12.5, 10.0, 12.1)]
        result = st.cmd_evaluate(Namespace(symbol="000001", store=str(store)))
        assert result["evaluated"] == 1
        assert result["results"][0]["symbol"] == "000001"

    def test_atomic_write_leaves_no_tmp(self, store, mock_run_tool):
        self._record(store, mock_run_tool)
        mock_run_tool.return_value = [_bar("2026-09-01", 10, 10, 10), _bar("2026-09-02", 12.5, 10.0, 12.1)]
        st.cmd_evaluate(Namespace(symbol=None, store=str(store)))
        assert store.exists()
        assert not (store.parent / (store.name + ".tmp")).exists()

    def test_record_during_evaluation_is_preserved(self, store, mock_run_tool):
        original = self._record(store, mock_run_tool)
        added = []

        def fetch(*args, **kwargs):
            added.append(st.cmd_record(_rec_args(store, symbol="000001")))
            return [_bar("2026-09-01", 10, 10, 10), _bar("2026-09-02", 12.5, 10.0, 12.1)]

        mock_run_tool.side_effect = fetch
        result = st.cmd_evaluate(Namespace(symbol=None, store=str(store)))
        summary = st.cmd_summary(Namespace(source=None, symbol=None, status="all", store=str(store)))
        assert result["closed"] == 1
        assert {r["id"] for r in summary["records"]} == {original["id"], added[0]["id"]}
        assert summary["summary"]["open"] == 1

    @pytest.mark.parametrize("outer_bars", [None, [_bar("2026-09-01", 10, 10, 10), _bar("2026-09-02", 12.5, 10, 12)]])
    def test_overlapping_evaluators_return_the_persisted_outcome(self, store, mock_run_tool, outer_bars):
        self._record(store, mock_run_tool)
        calls = 0

        def fetch(*args, **kwargs):
            nonlocal calls
            calls += 1
            if calls == 1:
                st.cmd_evaluate(Namespace(symbol=None, store=str(store)))
                return outer_bars
            return [_bar("2026-09-01", 10, 10, 10), _bar("2026-09-02", 10, 8.5, 9)]

        mock_run_tool.side_effect = fetch
        result = st.cmd_evaluate(Namespace(symbol=None, store=str(store)))
        summary = st.cmd_summary(Namespace(source=None, symbol=None, status="all", store=str(store)))
        assert result["results"][0]["outcome"] == summary["records"][0]["outcome"] == "stop_hit"
        assert result["results"][0]["return_pct"] == -10
        assert result["closed"] == 1
        assert result["still_open"] == 0

    def test_corrupt_store_is_not_silently_rewritten(self, store, mock_run_tool):
        self._record(store, mock_run_tool)
        with store.open("a", encoding="utf-8") as stream:
            stream.write('{"truncated":\n')
        original = store.read_bytes()
        mock_run_tool.return_value = [_bar("2026-09-01", 10, 10, 10), _bar("2026-09-02", 12.5, 10.0, 12.1)]
        result = st.cmd_evaluate(Namespace(symbol=None, store=str(store)))
        assert "error" in result
        assert store.read_bytes() == original

    def test_incomplete_signal_is_clean_error(self, store, mock_run_tool):
        store.write_text('{"id":"x","status":"open"}\n', encoding="utf-8")
        original = store.read_bytes()
        assert "error" in st.cmd_evaluate(Namespace(symbol=None, store=str(store)))
        assert store.read_bytes() == original


class TestSummary:
    def test_missing_store_is_empty_summary(self, store):
        result = st.cmd_summary(Namespace(source=None, symbol=None, status="all", store=str(store)))
        assert result["summary"]["total"] == 0
        assert result["summary"]["win_rate"] is None
        assert result["records"] == []

    def test_counts_win_rate_and_by_source(self, store, mock_run_tool):
        st.cmd_record(_rec_args(store, source="dragon-head"))
        st.cmd_record(_rec_args(store, source="dragon-head", symbol="000001", stop_price=8))
        st.cmd_record(_rec_args(store, source="hot-theme", symbol="300750"))
        # close #1 target_hit (+20), close #2 timeout_loss (-10), keep #3 open
        mock_run_tool.side_effect = [
            [_bar("2026-09-01", 10, 10, 10), _bar("2026-09-02", 12.5, 10.0, 12.1)],
            [_bar("2026-09-01", 10, 10, 10)] + [_bar(f"2026-09-0{d}", 10.1, 8.9, 9.0) for d in (2, 3, 4)],
            [_bar("2026-09-01", 10, 10, 10), _bar("2026-09-02", 10.5, 9.9, 10.2)],
        ]
        st.cmd_evaluate(Namespace(symbol=None, store=str(store)))
        result = st.cmd_summary(Namespace(source=None, symbol=None, status="all", store=str(store)))
        s = result["summary"]
        assert s["total"] == 3
        assert s["open"] == 1
        assert s["closed"] == 2
        assert s["target_hit"] == 1
        assert s["timeout_loss"] == 1
        assert s["win_rate"] == 50.0
        assert s["avg_return_pct"] == 5.0
        assert result["by_source"]["dragon-head"] == {
            "closed": 2,
            "wins": 1,
            "win_rate": 50.0,
            "avg_return_pct": 5.0,
            "return_samples": 2,
            "sample_warning": "Small observational sample; not strategy validation",
        }

    def test_filters(self, store, mock_run_tool):
        st.cmd_record(_rec_args(store, source="a"))
        st.cmd_record(_rec_args(store, symbol="000001", source="b"))
        by_symbol = st.cmd_summary(Namespace(source=None, symbol="000001", status="all", store=str(store)))
        assert by_symbol["summary"]["total"] == 1
        assert by_symbol["filters"]["symbol"] == "000001"
        by_source = st.cmd_summary(Namespace(source="a", symbol=None, status="all", store=str(store)))
        assert by_source["summary"]["total"] == 1
        by_status = st.cmd_summary(Namespace(source=None, symbol=None, status="open", store=str(store)))
        assert by_status["summary"]["total"] == 2
        by_status = st.cmd_summary(Namespace(source=None, symbol=None, status="closed", store=str(store)))
        assert by_status["summary"]["total"] == 0


def test_jsonl_roundtrip_via_cli(store, mock_run_tool):
    """End-to-end through main(): record then summary, argv-driven."""
    import sys

    argv = [
        "signal_tracker.py",
        "record",
        "600519",
        "--direction",
        "buy",
        "--entry-price",
        "10",
        "--date",
        "2026-09-01",
        "--store",
        str(store),
    ]
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(sys, "argv", argv)
        st.main()
    assert len(st._load_records(store)) == 1


def test_main_error_exits_nonzero(store, mock_run_tool, capsys):
    import sys

    mock_run_tool.return_value = None  # quote unavailable
    argv = ["signal_tracker.py", "record", "600519", "--direction", "buy", "--store", str(store)]
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(sys, "argv", argv)
        with pytest.raises(SystemExit) as exc:
            st.main()
    assert exc.value.code == 1
    out = json.loads(capsys.readouterr().out)
    assert "error" in out


def test_concurrent_cli_records_are_complete(store):
    script = Path(__file__).resolve().parents[1] / "tools" / "signal_tracker.py"

    def record(index):
        result = subprocess.run(
            [
                sys.executable,
                str(script),
                "record",
                "AAPL",
                "--direction",
                "buy",
                "--entry-price",
                "10",
                "--note",
                "信号" * 2000 + str(index),
                "--store",
                str(store),
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
        )
        assert result.returncode == 0, result.stderr
        return json.loads(result.stdout)

    with ThreadPoolExecutor(max_workers=6) as pool:
        written = list(pool.map(record, range(6)))
    summary = st.cmd_summary(Namespace(source=None, symbol=None, status="all", store=str(store)))
    assert summary["summary"]["total"] == 6
    assert {r["id"]: r["note"] for r in summary["records"]} == {r["id"]: r["note"] for r in written}


@pytest.mark.parametrize("missing_return", [None, float("nan"), True])
def test_source_summary_reports_return_sample_without_inventing_missing_returns(tmp_path, missing_return):
    from argparse import Namespace

    from tools import signal_tracker

    store = tmp_path / "signals.jsonl"
    rows = []
    for idx, ret in enumerate((10, -4, missing_return)):
        rows.append(
            {
                "id": str(idx),
                "symbol": "AAPL",
                "record_date": "2024-01-02",
                "status": "closed",
                "direction": "buy",
                "entry_price": 100,
                "horizon_days": 10,
                "source": "strategy-v1",
                "outcome": "timeout_profit" if idx == 0 else "timeout_loss",
                "return_pct": ret,
            }
        )
    store.write_text("\n".join(json.dumps(row) for row in rows) + "\n", encoding="utf-8")
    result = signal_tracker.cmd_summary(Namespace(store=str(store), source=None, symbol=None, status="all"))
    group = result["by_source"]["strategy-v1"]
    assert result["summary"]["avg_return_pct"] == 3
    assert group["avg_return_pct"] == 3
    assert group["return_samples"] == 2
    assert group["sample_warning"]


@pytest.mark.parametrize("basis", ["qfq", "total_return", "unknown", None])
def test_unverified_price_basis_never_closes_original_price_signal(store, mock_run_tool, basis):
    st.cmd_record(_rec_args(store, entry_price=100, stop_price=90, target_price=120))
    bars = [_bar("2026-09-01", 50, 50, 50), _bar("2026-09-02", 51, 50, 51)]
    for bar in bars:
        if basis is None:
            bar.pop("adjusted", None)
        else:
            bar["adjusted"] = basis
    mock_run_tool.return_value = bars
    result = st.cmd_evaluate(Namespace(symbol=None, store=str(store)))
    assert result["closed"] == 0
    assert result["results"][0]["outcome"] == "skipped_price_basis"
    assert (
        st.cmd_summary(Namespace(source=None, symbol=None, status="all", store=str(store)))["records"][0]["status"]
        == "open"
    )


def test_keyless_qfq_settles_when_no_corporate_action_and_price_consistent(store, mock_run_tool, freeze_now):
    st.cmd_record(_rec_args(store, date="2026-09-01", entry_price=100, stop_price=90, target_price=120, horizon_days=2))
    bars = [
        {"date": "2026-09-01", "open": 99, "high": 102, "low": 98, "close": 100, "adjusted": "qfq"},
        {"date": "2026-09-02", "open": 101, "high": 122, "low": 100, "close": 121, "adjusted": "qfq"},
    ]
    div_calls = []

    def fake_run(script, args, **kwargs):
        if script == "stock_data.py":
            return bars
        if script == "value_data.py" and args[0] == "dividends":
            div_calls.append(args)
            return {
                "source": "eastmoney",
                "as_of": "2026-09-18",
                "cache_bypassed": True,
                "history_current_through": "2026-09-18",
                "history_years_requested": 2,
                "splits_checked": True,
                "splits": [],
                "capital_gains_checked": True,
                "capital_gains": [],
                "corporate_actions_complete": True,
                "history": [{"ex_date": "2026-06-15", "cash_per_share": 1.2, "status": "实施分配"}],
                "calendar": [],
                "warnings": [],
            }
        return None

    mock_run_tool.side_effect = fake_run
    result = st.cmd_evaluate(Namespace(symbol=None, store=str(store)))
    assert result["closed"] == 1
    assert result["results"][0]["outcome"] == "target_hit"
    assert result["results"][0]["return_pct"] == 20.0
    assert "--market" not in div_calls[0]
    assert "--no-cache" in div_calls[0]
    saved = st._load_records(store)[0]
    assert saved["evaluation_price_basis"] == {
        "adjusted": "qfq",
        "factor": 1.0,
        "verification": "no_corporate_action_verified",
    }


def test_keyless_qfq_skips_when_ex_dividend_or_split_or_empty_history_or_price_outside_anchor(
    store, mock_run_tool, freeze_now
):
    # Case 1: ex-dividend inside window, empty history, split, unchecked splits, short window, or cached/stale history
    st.cmd_record(_rec_args(store, date="2026-09-01", entry_price=100, stop_price=90, target_price=120, horizon_days=2))
    bars = [
        {"date": "2026-09-01", "open": 99, "high": 102, "low": 98, "close": 100, "adjusted": "qfq"},
        {"date": "2026-09-02", "open": 101, "high": 122, "low": 100, "close": 121, "adjusted": "qfq"},
    ]
    base_div = {
        "source": "eastmoney",
        "as_of": "2026-09-18",
        "cache_bypassed": True,
        "history_current_through": "2026-09-18",
        "history_years_requested": 2,
        "splits_checked": True,
        "splits": [],
        "capital_gains_checked": True,
        "capital_gains": [],
        "corporate_actions_complete": True,
        "history": [{"ex_date": "2026-06-15", "cash_per_share": 1.2, "status": "实施分配"}],
        "calendar": [],
        "warnings": [],
    }
    cases = [
        {**base_div, "history": [{"ex_date": "2026-09-02", "cash_per_share": 2.0, "status": "实施分配"}]},
        {**base_div, "history": [], "warnings": ["no dividend history returned; absence is not interpreted as zero"]},
        {**base_div, "splits": [{"ex_date": "2026-09-02", "ratio": 2.0}]},
        {**base_div, "splits_checked": False},
        {**base_div, "capital_gains": [{"ex_date": "2026-09-02", "amount": 1.5}]},
        {**base_div, "capital_gains_checked": False},
        {**base_div, "corporate_actions_complete": False},
        {**base_div, "history_years_requested": 1},
        {**base_div, "cache_bypassed": False},
        {**base_div, "history_current_through": None},
        {**base_div, "history_current_through": "2026-09-01"},
    ]
    for payload in cases:
        mock_run_tool.side_effect = lambda script, args, p=payload, **kw: bars if script == "stock_data.py" else p
        res = st.cmd_evaluate(Namespace(symbol=None, store=str(store)))
        assert res["closed"] == 0
        assert res["results"][0]["outcome"] == "skipped_price_basis"

    # Case 2: entry price outside anchor bar [low, high] (e.g. entry=105 vs high=100) must skip
    store2 = store.with_name("signals2.jsonl")
    st.cmd_record(
        _rec_args(store2, date="2026-09-01", entry_price=105, stop_price=90, target_price=120, horizon_days=2)
    )
    tight_bars = [
        {"date": "2026-09-01", "open": 99, "high": 100, "low": 98, "close": 100, "adjusted": "qfq"},
        {"date": "2026-09-02", "open": 101, "high": 122, "low": 100, "close": 121, "adjusted": "qfq"},
    ]
    mock_run_tool.side_effect = lambda script, args, **kw: tight_bars if script == "stock_data.py" else base_div
    res2 = st.cmd_evaluate(Namespace(symbol=None, store=str(store2)))
    assert res2["closed"] == 0
    assert res2["results"][0]["outcome"] == "skipped_price_basis"


def test_keyless_us_total_return_uses_cli_without_market_flag(store, mock_run_tool, freeze_now):
    st.cmd_record(
        _rec_args(
            store, symbol="AAPL", date="2026-09-01", entry_price=200, stop_price=180, target_price=220, horizon_days=2
        )
    )
    bars = [
        {"date": "2026-09-01", "open": 199, "high": 202, "low": 198, "close": 200, "adjusted": "total_return"},
        {"date": "2026-09-02", "open": 201, "high": 225, "low": 200, "close": 222, "adjusted": "total_return"},
    ]
    seen_div_args = []

    def fake_run(script, args, **kwargs):
        if script == "stock_data.py":
            return bars
        if script == "value_data.py" and args[0] == "dividends":
            seen_div_args.append(args)
            return {
                "source": "yfinance",
                "as_of": "2026-09-18",
                "cache_bypassed": True,
                "history_current_through": "2026-09-18",
                "history_years_requested": 2,
                "splits_checked": True,
                "splits": [],
                "capital_gains_checked": True,
                "capital_gains": [],
                "corporate_actions_complete": True,
                "history": [{"ex_date": "2026-08-10", "cash_per_share": 0.25, "status": "paid"}],
                "calendar": [],
                "warnings": [],
            }
        return None

    mock_run_tool.side_effect = fake_run
    res = st.cmd_evaluate(Namespace(symbol=None, store=str(store)))
    assert res["closed"] == 1
    assert seen_div_args == [["dividends", "--symbol", "AAPL", "--mode", "history", "--years", "2", "--no-cache"]]


def test_keyless_us_dividends_provider_coverage_stops_before_last_bar_stays_unverified(
    store, mock_run_tool, monkeypatch
):
    import pandas as pd

    from tools import value_data

    class _NovNow(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 11, 26)

    monkeypatch.setattr(st, "datetime", _NovNow)
    monkeypatch.setattr(value_data, "market_now", lambda market: datetime(2026, 11, 26))
    st.cmd_record(
        _rec_args(
            store, symbol="AAPL", date="2026-11-23", entry_price=200, stop_price=180, target_price=220, horizon_days=2
        )
    )
    bars = [
        {"date": "2026-11-23", "open": 199, "high": 202, "low": 198, "close": 200, "adjusted": "total_return"},
        {"date": "2026-11-24", "open": 201, "high": 225, "low": 200, "close": 222, "adjusted": "total_return"},
    ]

    # Yahoo action-bearing daily history ends on 2026-09-12 -> must NOT verify 2026-11-23..11-24
    stale_ticker = Namespace(
        history=lambda **kw: pd.DataFrame(
            {"Close": [190.0, 195.0], "Dividends": [0.25, 0.0], "Stock Splits": [0.0, 0.0]},
            index=pd.DatetimeIndex(["2026-08-10", "2026-09-12"], tz="America/New_York", name="Date"),
        ),
        info={"currentPrice": 200.0, "currency": "USD"},
        calendar={},
    )
    monkeypatch.setattr("yfinance.Ticker", lambda s: stale_ticker)

    def bridge(script, args, **kwargs):
        if script == "stock_data.py":
            return bars
        if script == "value_data.py" and args[0] == "dividends":
            years = int(args[args.index("--years") + 1])
            return value_data.dividends(
                Namespace(
                    symbol=args[args.index("--symbol") + 1],
                    mode="history",
                    report_date="",
                    top=20,
                    years=years,
                    no_cache="--no-cache" in args,
                )
            )
        return None

    mock_run_tool.side_effect = bridge
    res = st.cmd_evaluate(Namespace(symbol=None, store=str(store)))
    assert res["closed"] == 0
    assert res["results"][0]["outcome"] == "skipped_price_basis"

    # Intervening ETF Capital Gains distribution must also reject factor-one verification
    capgain_ticker = Namespace(
        history=lambda **kw: pd.DataFrame(
            {
                "Close": [190.0, 222.0],
                "Dividends": [0.25, 0.0],
                "Stock Splits": [0.0, 0.0],
                "Capital Gains": [0.0, 1.5],
            },
            index=pd.DatetimeIndex(["2026-08-10", "2026-11-24"], tz="America/New_York", name="Date"),
        ),
        info={"currentPrice": 222.0, "currency": "USD"},
        calendar={},
    )
    monkeypatch.setattr("yfinance.Ticker", lambda s: capgain_ticker)
    res_cg = st.cmd_evaluate(Namespace(symbol=None, store=str(store)))
    assert res_cg["closed"] == 0
    assert res_cg["results"][0]["outcome"] == "skipped_price_basis"

    # Once Yahoo's action-bearing history actually covers through 2026-11-24 with no intervening events, verification succeeds
    fresh_ticker = Namespace(
        history=lambda **kw: pd.DataFrame(
            {"Close": [190.0, 222.0], "Dividends": [0.25, 0.0], "Stock Splits": [0.0, 0.0]},
            index=pd.DatetimeIndex(["2026-08-10", "2026-11-24"], tz="America/New_York", name="Date"),
        ),
        info={"currentPrice": 222.0, "currency": "USD"},
        calendar={},
    )
    monkeypatch.setattr("yfinance.Ticker", lambda s: fresh_ticker)
    res_ok = st.cmd_evaluate(Namespace(symbol=None, store=str(store)))
    assert res_ok["closed"] == 1
    assert res_ok["results"][0]["outcome"] == "target_hit"


def test_keyless_a_share_eastmoney_dividends_stays_unverified_without_allotment_coverage(
    store, mock_run_tool, monkeypatch
):
    import akshare as ak
    import pandas as pd

    from tools import value_data

    class _NovNow(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 11, 26)

    monkeypatch.setattr(st, "datetime", _NovNow)
    monkeypatch.setattr(value_data, "market_now", lambda market: datetime(2026, 11, 26))
    monkeypatch.setattr(
        ak,
        "stock_fhps_detail_em",
        lambda **kw: pd.DataFrame(
            {
                "报告期": ["2026-06-30"],
                "除权除息日": ["2026-08-28"],
                "现金分红-现金分红比例": [10.0],
                "送转股份-送转总比例": [0.0],
                "方案进度": ["实施分配"],
            }
        ),
    )
    monkeypatch.setattr("_subproc.run_tool", lambda *a, **kw: {"price": 100.0, "as_of": "2026-11-26"})

    st.cmd_record(
        _rec_args(
            store, symbol="600519", date="2026-11-23", entry_price=100, stop_price=90, target_price=120, horizon_days=2
        )
    )
    bars = [
        {"date": "2026-11-23", "open": 99, "high": 102, "low": 98, "close": 100, "adjusted": "qfq"},
        {"date": "2026-11-24", "open": 101, "high": 122, "low": 100, "close": 121, "adjusted": "qfq"},
    ]

    def bridge(script, args, **kwargs):
        if script == "stock_data.py":
            return bars
        if script == "value_data.py" and args[0] == "dividends":
            years = int(args[args.index("--years") + 1])
            return value_data.dividends(
                Namespace(
                    symbol=args[args.index("--symbol") + 1],
                    mode="history",
                    report_date="",
                    top=20,
                    years=years,
                    no_cache="--no-cache" in args,
                )
            )
        return None

    mock_run_tool.side_effect = bridge
    res = st.cmd_evaluate(Namespace(symbol=None, store=str(store)))
    assert res["closed"] == 0
    assert res["results"][0]["outcome"] == "skipped_price_basis"


def test_verified_adjustment_factor_keeps_split_return_correct(store, mock_run_tool):
    st.cmd_record(_rec_args(store, entry_price=100, stop_price=90, target_price=120, horizon_days=1))
    bars = [_bar("2026-09-01", 50, 50, 50), _bar("2026-09-02", 51, 50, 51)]
    for bar, factor in zip(bars, [0.5, 1]):
        bar.update(adjusted="qfq", adjustment_factor=factor)
    mock_run_tool.return_value = bars
    result = st.cmd_evaluate(Namespace(symbol=None, store=str(store)))
    assert result["results"][0]["outcome"] == "timeout_profit"
    assert result["results"][0]["return_pct"] == 2
    saved = st.cmd_summary(Namespace(source=None, symbol=None, status="all", store=str(store)))["records"][0]
    assert saved["entry_price"] == 100
    assert saved["exit_price"] == 102
    assert saved["evaluation_price_basis"]["factor"] == 0.5


def test_decimal_adjustment_preserves_threshold_and_original_prices(store, mock_run_tool):
    st.cmd_record(_rec_args(store, entry_price=2, stop_price=1, target_price=3))
    bars = [_bar("2026-09-01", 0.2, 0.2, 0.2), _bar("2026-09-02", 0.3, 0.2, 0.25)]
    for bar in bars:
        bar.update(adjusted="qfq", adjustment_factor=0.1)
    mock_run_tool.return_value = bars

    result = st.cmd_evaluate(Namespace(symbol=None, store=str(store)))

    assert result["closed"] == 1
    assert result["results"][0]["outcome"] == "target_hit"
    assert result["results"][0]["return_pct"] == 50
    saved = st._load_records(store)[0]
    assert {key: saved[key] for key in ("entry_price", "target_price", "stop_price")} == {
        "entry_price": 2,
        "target_price": 3,
        "stop_price": 1,
    }
    assert saved["exit_price"] == 3
    assert isinstance(json.loads(json.dumps(saved))["exit_price"], (int, float))
    assert saved["evaluation_price_basis"]["factor"] == 0.1


def test_weekend_quote_settles_against_actual_price_date(store, mock_run_tool):
    mock_run_tool.return_value = {"price": 100, "data_as_of": "2026-09-04"}
    rec = st.cmd_record(
        _rec_args(store, date="2026-09-05", entry_price=None, stop_price=90, target_price=120, horizon_days=1)
    )
    assert rec["price_as_of"] == "2026-09-04"
    bars = [_bar("2026-09-04", 50, 50, 50), _bar("2026-09-07", 51, 50, 51)]
    for bar, factor in zip(bars, [0.5, 1]):
        bar.update(adjusted="qfq", adjustment_factor=factor)
    mock_run_tool.return_value = bars

    result = st.cmd_evaluate(Namespace(symbol=None, store=str(store)))

    assert result["results"][0]["outcome"] == "timeout_profit"
    assert result["results"][0]["return_pct"] == 2
    saved = st._load_records(store)[0]
    assert saved["exit_price"] == 102
    assert saved["evaluation_price_basis"]["factor"] == 0.5


def test_legacy_signal_does_not_guess_factor_on_ex_date(store, mock_run_tool):
    st.cmd_record(_rec_args(store, date="2026-09-01", entry_price=100, stop_price=90, target_price=120, horizon_days=1))
    bars = [
        _bar("2026-08-31", 100, 100, 100),
        _bar("2026-09-01", 50, 50, 50),
        _bar("2026-09-02", 51, 50, 51),
    ]
    for bar, factor in zip(bars, [1, 0.5, 0.5]):
        bar.update(adjusted="qfq", adjustment_factor=factor)
    mock_run_tool.return_value = bars

    result = st.cmd_evaluate(Namespace(symbol=None, store=str(store)))

    assert result["closed"] == 0
    assert result["results"][0]["outcome"] == "skipped_price_basis"
    assert st._load_records(store)[0]["status"] == "open"


def test_non_trading_day_uses_prior_bar_when_factor_is_unchanged(store, mock_run_tool):
    st.cmd_record(_rec_args(store, date="2026-09-05", entry_price=100, stop_price=90, target_price=120, horizon_days=1))
    bars = [_bar("2026-09-04", 100, 100, 100), _bar("2026-09-07", 101, 100, 101)]
    for bar in bars:
        bar.update(adjusted="qfq", adjustment_factor=1)
    mock_run_tool.return_value = bars

    result = st.cmd_evaluate(Namespace(symbol=None, store=str(store)))

    assert result["results"][0]["outcome"] == "timeout_profit"
    assert result["results"][0]["return_pct"] == 1
    assert st._load_records(store)[0]["evaluation_price_basis"]["factor"] == 1


def test_future_quote_date_is_rejected_before_recording(store, mock_run_tool):
    mock_run_tool.return_value = {"price": 100, "data_as_of": "2026-09-07"}
    result = st.cmd_record(_rec_args(store, date="2026-09-01", entry_price=None, target_price=120, stop_price=90))
    assert "error" in result
    assert not store.exists()


def test_legacy_future_quote_date_is_rejected_during_evaluation(store, mock_run_tool):
    rec = st.cmd_record(
        _rec_args(store, date="2026-09-01", entry_price=100, target_price=120, stop_price=90, horizon_days=1)
    )
    rec["price_as_of"] = "2026-09-07"
    store.write_text(json.dumps(rec) + "\n", encoding="utf-8")
    bars = [
        _bar("2026-09-01", 50, 50, 50),
        _bar("2026-09-07", 100, 100, 100),
        _bar("2026-09-08", 102, 100, 102),
    ]
    for bar, factor in zip(bars, [0.5, 1, 1]):
        bar.update(adjusted="qfq", adjustment_factor=factor)
    mock_run_tool.return_value = bars

    result = st.cmd_evaluate(Namespace(symbol=None, store=str(store)))

    assert result["closed"] == 0
    assert result["results"][0]["outcome"] == "skipped_price_basis"


def test_iso_quote_timestamp_uses_market_local_date(store, mock_run_tool):
    mock_run_tool.return_value = {"price": 100, "data_as_of": "2026-09-04T20:00:00+00:00"}
    rec = st.cmd_record(
        _rec_args(
            store,
            symbol="AAPL",
            date="2026-09-04",
            entry_price=None,
            stop_price=90,
            target_price=120,
            horizon_days=1,
        )
    )
    assert rec["price_date"] == "2026-09-04"
    bars = [
        _bar("2026-09-03", 100, 100, 100),
        _bar("2026-09-04", 50, 50, 50),
        _bar("2026-09-07", 51, 50, 51),
    ]
    for bar, factor in zip(bars, [1, 0.5, 0.5]):
        bar.update(adjusted="qfq", adjustment_factor=factor)
    mock_run_tool.return_value = bars

    result = st.cmd_evaluate(Namespace(symbol=None, store=str(store)))

    assert result["results"][0]["outcome"] == "timeout_profit"
    assert result["results"][0]["return_pct"] == 2


@pytest.mark.parametrize(
    ("symbol", "host_timezone", "record_date", "exit_date", "next_date"),
    [
        ("AAPL", "Asia/Shanghai", "2026-10-05", "2026-10-06", "2026-10-07"),
        ("600519", "America/New_York", "2026-10-06", "2026-10-07", "2026-10-08"),
    ],
)
def test_default_record_date_uses_symbol_market_timezone(
    store, mock_run_tool, monkeypatch, symbol, host_timezone, record_date, exit_date, next_date
):
    from datetime import timezone
    from zoneinfo import ZoneInfo

    fixed = datetime(2026, 10, 6, 0, 0, tzinfo=timezone.utc)

    class FrozenDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            if tz is None:
                return fixed.astimezone(ZoneInfo(host_timezone)).replace(tzinfo=None)
            return fixed.astimezone(tz)

    monkeypatch.setattr(st, "datetime", FrozenDateTime)
    mock_run_tool.return_value = {"price": 100, "data_as_of": "2026-10-06T00:00:00+00:00"}
    rec = st.cmd_record(
        _rec_args(store, symbol=symbol, date=None, entry_price=None, target_price=110, stop_price=90, horizon_days=1)
    )
    assert rec["record_date"] == record_date
    assert rec["price_date"] == record_date
    bars = [
        _bar(record_date, 100, 100, 100),
        _bar(exit_date, 111, 100, 109),
        _bar(next_date, 95, 95, 95),
    ]
    mock_run_tool.return_value = bars

    result = st.cmd_evaluate(Namespace(symbol=None, store=str(store)))

    assert result["results"][0]["outcome"] == "target_hit"
    assert result["results"][0]["return_pct"] == 10
    assert result["results"][0]["exit_date"] == exit_date


def test_batch_deadline_returns_and_persists_completed_results(store, mock_run_tool, monkeypatch):
    for symbol in ["600519", "000001", "300001", "600000", "000002"]:
        st.cmd_record(_rec_args(store, symbol=symbol))
    elapsed = 0
    monkeypatch.setattr(st.time, "monotonic", lambda: elapsed)

    def fetch(*args, timeout, **kwargs):
        nonlocal elapsed
        elapsed += min(80, timeout)
        if timeout < 80:
            return None
        return [_bar("2026-09-01", 10, 10, 10), _bar("2026-09-02", 13, 10, 12)]

    mock_run_tool.side_effect = fetch
    result = st.cmd_evaluate(Namespace(symbol=None, store=str(store)))
    assert elapsed == 270
    assert result["closed"] == 3
    assert result["deferred"] == 1
    assert result["still_open"] == 2
    assert result["complete"] is False
    assert result["warnings"]
    summary = st.cmd_summary(Namespace(source=None, symbol=None, status="all", store=str(store)))
    assert summary["summary"]["closed"] == 3
    assert summary["summary"]["open"] == 2


def test_deadline_retry_reaches_signals_after_slow_failures(store, mock_run_tool, monkeypatch):
    for symbol in ("BAD1", "BAD2", "BAD3", "AAPL"):
        st.cmd_record(_rec_args(store, symbol=symbol))
    elapsed = 0
    calls = []
    monkeypatch.setattr(st.time, "monotonic", lambda: elapsed)

    def fetch(script, args, timeout, **kwargs):
        nonlocal elapsed
        calls.append(args[1])
        if args[1].startswith("BAD"):
            elapsed += timeout
            return None
        return [_bar("2026-09-01", 10, 10, 10), _bar("2026-09-02", 13, 10, 12)]

    mock_run_tool.side_effect = fetch
    args = Namespace(symbol=None, store=str(store))
    first = st.cmd_evaluate(args)
    assert first["deferred"] == 1
    assert first["closed"] == 0
    assert calls == ["BAD1", "BAD2", "BAD3"]
    calls.clear()
    second = st.cmd_evaluate(args)
    assert calls[0] == "AAPL"
    assert second["closed"] == 1
    saved = {rec["symbol"]: rec for rec in st._load_records(store, strict=True)}
    assert set(saved) == {"BAD1", "BAD2", "BAD3", "AAPL"}
    assert saved["AAPL"]["status"] == "closed"
    assert saved["AAPL"]["outcome"] == "target_hit"
    assert all(saved[symbol]["status"] == "open" for symbol in ("BAD1", "BAD2", "BAD3"))


def test_retry_queue_preserves_closed_filtered_and_concurrently_added_records(store, mock_run_tool, monkeypatch):
    signals = [st.cmd_record(_rec_args(store, symbol="AAPL", note=f"signal-{i}")) for i in range(4)]
    other = st.cmd_record(_rec_args(store, symbol="MSFT"))
    closed = st.cmd_record(_rec_args(store, symbol="GOOG"))
    mock_run_tool.return_value = [_bar("2026-09-01", 10, 10, 10), _bar("2026-09-02", 13, 10, 12)]
    st.cmd_evaluate(Namespace(symbol="GOOG", store=str(store)))
    before = st._load_records(store, strict=True)
    elapsed = 0
    added = []
    monkeypatch.setattr(st.time, "monotonic", lambda: elapsed)

    def fetch(script, args, timeout, **kwargs):
        nonlocal elapsed
        if not added:
            added.append(st.cmd_record(_rec_args(store, symbol="TSLA")))
        elapsed += timeout
        return None

    mock_run_tool.side_effect = fetch
    result = st.cmd_evaluate(Namespace(symbol="AAPL", store=str(store)))
    assert result["closed"] == 0
    assert result["deferred"] == 1
    saved = st._load_records(store, strict=True)
    assert [rec["id"] for rec in saved[:4]] == [signals[3]["id"], *(rec["id"] for rec in signals[:3])]
    assert saved[4] == other
    assert saved[5] == before[5]
    assert saved[5]["id"] == closed["id"]
    assert saved[5]["status"] == "closed"
    assert saved[6] == added[0]
    assert {rec["id"] for rec in saved} == {rec["id"] for rec in [*before, *added]}


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX file permissions")
def test_record_creates_private_store_even_with_permissive_umask(store):
    import os
    import stat

    previous = os.umask(0o022)
    try:
        assert "error" not in st.cmd_record(_rec_args(store))
    finally:
        os.umask(previous)
    assert stat.S_IMODE(store.stat().st_mode) == 0o600


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX file-size limit")
def test_failed_append_preserves_valid_store(store):
    import textwrap

    assert "error" not in st.cmd_record(_rec_args(store))
    original = store.read_bytes()
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            textwrap.dedent("""\
            import resource
            import signal
            import sys
            from pathlib import Path
            from tools import signal_tracker as st
            from tests.test_signal_tracker import _rec_args

            signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
            resource.setrlimit(resource.RLIMIT_FSIZE, (1024, 1024))
            result = st.cmd_record(_rec_args(Path(sys.argv[1]), note="x" * 5000))
            assert "error" in result
            """),
            str(store),
        ],
        cwd=Path(__file__).resolve().parents[1],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    assert store.read_bytes() == original
    assert len(st._load_records(store, strict=True)) == 1


def test_evaluate_reuses_successful_kline_across_same_symbol_signals(store, mock_run_tool):
    st.cmd_record(_rec_args(store, symbol="600519", date="2026-09-01", horizon_days=3, target_price=12))
    st.cmd_record(_rec_args(store, symbol="600519", date="2026-09-01", horizon_days=10, target_price=12))
    mock_run_tool.return_value = [_bar("2026-09-01", 10, 10, 10), _bar("2026-09-02", 12.5, 10.0, 12.1)]
    result = st.cmd_evaluate(Namespace(symbol=None, store=str(store)))
    assert result["evaluated"] == 2
    assert result["closed"] == 2
    assert mock_run_tool.call_count == 1


def test_evaluate_slices_shared_kline_to_each_signals_window(store, mock_run_tool):
    from datetime import date, timedelta

    today = date.today()
    old_date = (today - timedelta(days=200)).isoformat()
    recent_date = (today - timedelta(days=5)).isoformat()
    hit_date = (today - timedelta(days=3)).isoformat()

    old_rec = st.cmd_record(_rec_args(store, symbol="600519", date=old_date, horizon_days=10, target_price=12))
    recent_rec = st.cmd_record(_rec_args(store, symbol="600519", date=recent_date, horizon_days=10, target_price=12))
    recent_need = st._kline_count(recent_rec)

    # Build a history larger than recent_need ending today, with a corrupt close=0 bar older than recent_rec's window.
    total_bars = recent_need + 40
    start = today - timedelta(days=total_bars - 1)
    bars = []
    for i in range(total_bars):
        day = (start + timedelta(days=i)).isoformat()
        if i == 5:
            bars.append({"date": day, "open": 0, "high": 0, "low": 0, "close": 0})
        elif day == hit_date:
            bars.append(_bar(day, 12.5, 10.0, 12.1))
        else:
            bars.append(_bar(day, 10.2, 9.8, 10.0))

    mock_run_tool.return_value = bars
    result = st.cmd_evaluate(Namespace(symbol=None, store=str(store)))
    assert mock_run_tool.call_count == 1
    by_id = {row["id"]: row for row in result["results"]}
    assert by_id[old_rec["id"]]["outcome"] == "skipped_no_data"
    assert by_id[recent_rec["id"]]["outcome"] == "target_hit"


@pytest.mark.parametrize("invalid", [{"high": 9, "low": 11}, {"open": 12}, {"close": 12}])
def test_invalid_ohlc_never_closes_signal(store, mock_run_tool, invalid):
    st.cmd_record(_rec_args(store, horizon_days=1))
    original = store.read_bytes()
    mock_run_tool.return_value = [
        _bar("2026-09-01", 10, 10, 10),
        {**_bar("2026-09-02", 11, 9, 10), **invalid},
    ]
    result = st.cmd_evaluate(Namespace(symbol=None, store=str(store)))
    assert result["results"][0]["outcome"] == "skipped_no_data"
    assert store.read_bytes() == original


@pytest.mark.parametrize("direction", ["buy", "sell"])
def test_timeout_flat_is_neither_win_nor_loss(store, mock_run_tool, direction):
    st.cmd_record(_rec_args(store, direction=direction, horizon_days=1, target_price=None, stop_price=None))
    mock_run_tool.return_value = [_bar("2026-09-01", 10, 10, 10), _bar("2026-09-02", 11, 9, 10)]
    result = st.cmd_evaluate(Namespace(symbol=None, store=str(store)))
    assert result["results"][0]["outcome"] == "timeout_flat"
    summary = st.cmd_summary(Namespace(store=str(store), source=None, symbol=None, status="all"))["summary"]
    assert summary["timeout_flat"] == summary["closed"] == 1
    assert summary["timeout_loss"] == summary["timeout_profit"] == summary["win_rate"] == 0
