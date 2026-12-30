import json
from pathlib import Path
from unittest.mock import patch

import pytest

from tools.watchlist import analyze_watchlist, get_watchlist


def test_shared_watchlist_identity(tmp_path, monkeypatch):
    examples = json.loads((Path(__file__).parent / "fixtures/instrument_identity.json").read_text(encoding="utf-8"))
    path = tmp_path / "watchlist.json"
    monkeypatch.setenv("STOCK_WATCHLIST_FILE", str(path))
    for example in examples["valid"]:
        path.write_text(json.dumps({"symbols": example["input"]}))
        assert get_watchlist()["symbols"] == example["symbols"]
    for symbol in examples["invalid"]:
        path.write_text(json.dumps({"symbols": [symbol]}))
        with pytest.raises(ValueError):
            get_watchlist()


class TestAnalyzeWatchlist:
    @pytest.mark.parametrize("workers", [0, -1, 1.5])
    @patch("tools.watchlist.gather_analysis", return_value=None)
    def test_invalid_workers_is_clean_error(self, mock_gather, workers):
        assert "error" in analyze_watchlist(["AAPL"], workers=workers)

    @pytest.mark.parametrize(
        "data", [None, {}, {"quote": None, "kline": [], "technical": {"error": "down"}}, {"quote": {"price": None}}]
    )
    @patch("tools.watchlist.gather_analysis")
    def test_empty_or_error_results_count_as_failed(self, mock_gather, data):
        mock_gather.return_value = data
        result = analyze_watchlist(["AAPL"])
        assert result["summary"] == {"total": 1, "success": 0, "failed": 1}
        assert result["results"]["AAPL"] == data

    @patch("tools.watchlist.gather_analysis")
    def test_all_success(self, mock_gather):
        mock_gather.return_value = {"quote": {"price": 100}, "kline": []}
        result = analyze_watchlist(["600519", "000001"])
        assert result["summary"]["total"] == 2
        assert result["summary"]["success"] == 2
        assert result["summary"]["failed"] == 0
        assert "600519" in result["results"]
        assert "000001" in result["results"]
        assert result["results"]["600519"] == {"quote": {"price": 100}, "kline": []}

    @patch("tools.watchlist.gather_analysis")
    def test_partial_failure(self, mock_gather):
        def side_effect(symbol, **kwargs):
            if symbol == "INVALID":
                raise RuntimeError("fetch failed")
            return {"quote": {"price": 50}}

        mock_gather.side_effect = side_effect
        result = analyze_watchlist(["600519", "INVALID"])
        assert result["summary"]["total"] == 2
        assert result["summary"]["success"] == 1
        assert result["summary"]["failed"] == 1
        assert result["results"]["600519"] == {"quote": {"price": 50}}
        assert result["results"]["INVALID"] is None

    @patch("tools.watchlist.gather_analysis")
    def test_all_fail(self, mock_gather):
        mock_gather.side_effect = Exception("network error")
        result = analyze_watchlist(["A", "B", "C"])
        assert result["summary"]["total"] == 3
        assert result["summary"]["success"] == 0
        assert result["summary"]["failed"] == 3
        for v in result["results"].values():
            assert v is None

    @patch("tools.watchlist.gather_analysis")
    def test_single_stock(self, mock_gather):
        mock_gather.return_value = {"technical": {"signal_score": 85}}
        result = analyze_watchlist(["300750"])
        assert result["summary"]["total"] == 1
        assert result["summary"]["success"] == 1
        assert result["results"]["300750"] == {"technical": {"signal_score": 85}}

    @patch("tools.watchlist.gather_analysis")
    def test_workers_param(self, mock_gather):
        mock_gather.return_value = {"quote": {"price": 100}}
        result = analyze_watchlist(["600519", "000001", "300750"], workers=1)
        assert result["summary"]["success"] == 3

    @patch("tools.watchlist.gather_analysis")
    def test_empty_list(self, mock_gather):
        result = analyze_watchlist([])
        assert result["summary"]["total"] == 0
        assert result["summary"]["success"] == 0
        assert result["summary"]["failed"] == 0
        assert result["results"] == {}
        mock_gather.assert_not_called()


class TestMain:
    @patch("tools.watchlist.analyze_watchlist")
    def test_analyze_command(self, mock_analyze, capsys):
        mock_analyze.return_value = {
            "results": {"600519": {"quote": {}}},
            "summary": {"total": 1, "success": 1, "failed": 0},
        }
        import tools.watchlist

        with patch("sys.argv", ["watchlist.py", "analyze", "600519,000001"]):
            tools.watchlist.main()
        mock_analyze.assert_called_once_with(["600519", "000001"], workers=3)
        output = capsys.readouterr().out
        data = json.loads(output)
        assert data["summary"]["total"] == 1

    @patch("tools.watchlist.analyze_watchlist")
    def test_custom_workers(self, mock_analyze, capsys):
        mock_analyze.return_value = {"results": {}, "summary": {"total": 0, "success": 0, "failed": 0}}
        import tools.watchlist

        with patch("sys.argv", ["watchlist.py", "analyze", "600519", "--workers", "5"]):
            tools.watchlist.main()
        mock_analyze.assert_called_once_with(["600519"], workers=5)

    def test_no_command_exits(self):
        import tools.watchlist

        with patch("sys.argv", ["watchlist.py"]):
            with pytest.raises(SystemExit) as exc_info:
                tools.watchlist.main()
            assert exc_info.value.code == 1

    def test_list_command_reads_dsh_watchlist(self, monkeypatch, tmp_path, capsys):
        path = tmp_path / "watchlist.json"
        path.write_text(
            json.dumps({"version": 1, "symbols": ["600519", "sh600519", "00700.HK", "700.hk", "0700.HK"]}),
            encoding="utf-8",
        )
        monkeypatch.setenv("STOCK_WATCHLIST_FILE", str(path))
        import tools.watchlist

        with patch("sys.argv", ["watchlist.py", "list"]):
            tools.watchlist.main()
        assert json.loads(capsys.readouterr().out) == {"symbols": ["600519", "00700.HK"], "count": 2}

    def test_bare_symbol_flows_to_analysis_unchanged(self, monkeypatch, tmp_path):
        path = tmp_path / "watchlist.json"
        path.write_text(json.dumps({"symbols": ["600519"]}), encoding="utf-8")
        monkeypatch.setenv("STOCK_WATCHLIST_FILE", str(path))
        seen = []
        monkeypatch.setattr(
            "tools.watchlist.gather_analysis",
            lambda symbol, **kwargs: seen.append(symbol) or {"quote": {"price": 100}},
        )
        result = analyze_watchlist(get_watchlist()["symbols"])
        assert seen == ["600519"]
        assert result["summary"]["success"] == 1

    def test_missing_watchlist_is_empty(self, monkeypatch, tmp_path):

        monkeypatch.setenv("STOCK_WATCHLIST_FILE", str(tmp_path / "missing.json"))
        assert get_watchlist() == {"symbols": [], "count": 0}

    def test_dsh_home_watchlist_default(self, monkeypatch, tmp_path):
        path = tmp_path / "stock-analysis" / "watchlist.json"
        path.parent.mkdir()
        path.write_text(json.dumps({"symbols": ["AAPL"]}), encoding="utf-8")
        monkeypatch.delenv("STOCK_WATCHLIST_FILE", raising=False)
        monkeypatch.setenv("DSH_HOME", str(tmp_path))
        assert get_watchlist()["symbols"] == ["AAPL"]

    def test_empty_symbols_exits(self, capsys):
        import tools.watchlist

        with patch("sys.argv", ["watchlist.py", "analyze", ",,,"]):
            with pytest.raises(SystemExit) as exc_info:
                tools.watchlist.main()
            assert exc_info.value.code == 1


def test_watchlist_limit_after_deduplication(tmp_path, monkeypatch, capsys):
    from tools.watchlist import main

    path = tmp_path / "watchlist.json"
    monkeypatch.setenv("STOCK_WATCHLIST_FILE", str(path))
    symbols = ["600519", "sh600519"] + [f"S{i}" for i in range(29)]
    path.write_text(json.dumps({"symbols": symbols}), encoding="utf-8")
    assert get_watchlist()["count"] == 30
    path.write_text(json.dumps({"symbols": [*symbols, "MSFT"]}), encoding="utf-8")
    with patch("sys.argv", ["watchlist.py", "list"]), pytest.raises(SystemExit) as error:
        main()
    assert error.value.code == 1
    assert "30" in json.loads(capsys.readouterr().out)["error"]


@patch("tools.watchlist.gather_analysis", return_value={"quote": {"price": 1}})
def test_equivalent_symbols_are_collected_once(gather, capsys):
    from tools.watchlist import main

    with patch("sys.argv", ["watchlist.py", "analyze", "600519,sh600519,700.HK,00700.HK,AAPL,aapl,AAPL"]):
        assert main() is None
    result = json.loads(capsys.readouterr().out)
    assert gather.call_count == 3
    assert set(result["results"]) == {"600519", "700.HK", "AAPL"}
    assert result["summary"] == {"total": 3, "success": 3, "failed": 0}


@patch("tools.watchlist.gather_analysis", return_value={"quote": {"price": 1}})
def test_list_and_batch_keep_explicit_index_symbols_separate(gather, tmp_path, monkeypatch):
    path = tmp_path / "watchlist.json"
    path.write_text(json.dumps({"symbols": ["399006", "sz399006", "SZ399006", "000001", "sh000001", "sz000001"]}))
    monkeypatch.setenv("STOCK_WATCHLIST_FILE", str(path))
    symbols = get_watchlist()["symbols"]
    assert symbols == ["399006", "sz399006", "000001", "sh000001"]
    result = analyze_watchlist([*symbols, "SZ399006", "sz000001"])
    assert set(result["results"]) == {"399006", "sz399006", "000001", "sh000001"}
    assert gather.call_count == result["summary"]["total"] == 4


def test_index_pair_cli_and_history_dispatch(tmp_path, monkeypatch):
    import subprocess
    import sys
    from types import SimpleNamespace

    import gather

    from tools import stock_data, watchlist

    symbols = ["399006", "sz399006"]
    path = tmp_path / "watchlist.json"
    path.write_text(json.dumps({"version": 2, "instruments": symbols}))
    monkeypatch.setenv("STOCK_WATCHLIST_FILE", str(path))
    read = subprocess.run([sys.executable, watchlist.__file__, "list"], capture_output=True)
    assert read.returncode == 0
    assert json.loads(read.stdout) == {"symbols": symbols, "count": 2}

    # Keep the real gather → K-line CLI dispatch and Tencent row selection.
    from _inproc import _dispatch_stock_data

    def offline(script, args, **kwargs):
        if script == "stock_data.py" and args[0] == "kline":
            return json.dumps(_dispatch_stock_data(args, 10))
        return None

    rows = {
        "day": [["2025-01-02", "40", "42", "43", "39", "100"]],
        "qfqday": [["2025-01-02", "10", "12", "13", "9", "100"]],
    }
    response = SimpleNamespace(json=lambda: {"code": 0, "data": {"sz399006": rows}})
    monkeypatch.setattr(gather, "_run", offline)
    monkeypatch.setattr("_stock_providers._disk_cache_get", lambda key: "tencent")
    monkeypatch.setattr(stock_data, "http_get", lambda *a, **kw: response)
    result = analyze_watchlist(json.loads(read.stdout)["symbols"])["results"]
    bare, index = (result[s]["kline"][0] for s in symbols)
    assert (bare["close"], bare["adjusted"]) == (12, "qfq")
    assert (index["close"], index["adjusted"]) == (42, "none")


@pytest.mark.parametrize(
    "payload",
    [
        {"version": 3, "symbols": ["AAPL"]},
        {"version": 2, "instruments": ["399006"], "symbols": ["AAPL"]},
        {"version": 1, "instruments": ["399006"], "symbols": ["AAPL"]},
        {"version": 2, "symbols": ["AAPL"]},
    ],
)
def test_reject_ambiguous_watchlist_files(tmp_path, monkeypatch, payload):
    import subprocess
    import sys

    from tools import watchlist

    path = tmp_path / "watchlist.json"
    path.write_text(json.dumps(payload))
    monkeypatch.setenv("STOCK_WATCHLIST_FILE", str(path))
    read = subprocess.run([sys.executable, watchlist.__file__, "list"], capture_output=True)
    assert read.returncode != 0
    assert json.loads(read.stdout)["error"]
