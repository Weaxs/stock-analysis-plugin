import subprocess
import sys
from unittest.mock import MagicMock, patch

import pytest

from tools._subproc import find_python, run_tool


@pytest.mark.parametrize(
    "module,handler,argv",
    [
        ("backtest", "run_backtest", ["run", "unused", "AAPL"]),
        ("alert_rules", "check_rules", ["check", "AAPL", "--rules", "[]"]),
        ("report_renderer", "render", ["stock", "--input-b64", "e30="]),
        ("market_regime", "detect_regime", ["detect", "US"]),
        ("stock_data", "cmd_quote", ["quote", "AAPL"]),
    ],
)
def test_cli_errors_have_nonzero_status(monkeypatch, capsys, module, handler, argv):
    import importlib
    import json

    tool = importlib.import_module(f"tools.{module}")
    monkeypatch.setattr(tool, handler, lambda *a, **kw: {"error": "unavailable"})
    monkeypatch.setattr(sys, "argv", [module + ".py", *argv])
    with pytest.raises(SystemExit) as exc:
        tool.main()
    assert exc.value.code == 1
    assert json.loads(capsys.readouterr().out) == {"error": "unavailable"}


class TestRunToolArgv:
    """run_tool spawns an argv list with no shell: user-controlled symbols/queries
    arrive as one literal list element, never interpolated into a shell command."""

    def test_args_passed_as_argv_list(self):
        # 接线语义：cmd[0] 必须是 find_python() 的返回值 —— 哨兵值钉住这条接线，
        # 而不是断言 run_tool 与自身比较（恒真）。
        sentinel = patch("tools._subproc.find_python", return_value="/sentinel/python")
        with sentinel, patch("tools._subproc.subprocess.run") as mock_run:
            mock_run.return_value = MagicMock(returncode=0, stdout="{}")
            result = run_tool("stock_data.py", ["quote", "600519"])
        cmd = mock_run.call_args[0][0]
        assert not {"start_new_session", "creationflags"} & mock_run.call_args.kwargs.keys()
        assert isinstance(cmd, list)
        assert cmd[0] == "/sentinel/python"
        assert cmd[1].endswith("stock_data.py")
        assert cmd[2:] == ["quote", "600519"]
        assert not mock_run.call_args.kwargs.get("shell")
        assert result == {}

    def test_malicious_symbol_stays_single_element(self):
        evil = '600519"; rm -rf / #'
        with patch("tools._subproc.subprocess.run") as mock_run:
            mock_run.return_value = MagicMock(returncode=0, stdout="")
            result = run_tool("stock_data.py", ["quote", evil])
        cmd = mock_run.call_args[0][0]
        assert cmd.count(evil) == 1
        assert not mock_run.call_args.kwargs.get("shell")
        assert result is None


class TestRunToolFailureSentinel:
    """The unified failure contract is None (the four copies disagreed: two
    returned {}, two returned None) — callers pick their own `or {}`/`or []`."""

    def test_nonzero_exit_returns_none(self):
        with patch("tools._subproc.subprocess.run") as mock_run:
            mock_run.return_value = MagicMock(returncode=2, stdout="{}")
            assert run_tool("stock_data.py", ["quote", "600519"]) is None

    def test_invalid_json_returns_none(self):
        with patch("tools._subproc.subprocess.run") as mock_run:
            mock_run.return_value = MagicMock(returncode=0, stdout="not json")
            assert run_tool("stock_data.py", ["quote", "600519"]) is None

    def test_timeout_returns_none(self):
        with patch(
            "tools._subproc.subprocess.run",
            side_effect=subprocess.TimeoutExpired(cmd="x", timeout=30),
        ):
            assert run_tool("stock_data.py", ["quote", "600519"]) is None


class TestRunToolRawStdout:
    """parse_json=False serves gather.py's contract: stripped raw stdout, leaving
    JSON parsing to the caller."""

    def test_json_stdout_stays_string(self):
        with patch("tools._subproc.subprocess.run") as mock_run:
            mock_run.return_value = MagicMock(returncode=0, stdout='{"a": 1}\n')
            assert run_tool("stock_data.py", ["quote", "600519"], parse_json=False) == '{"a": 1}'

    def test_failure_still_returns_none(self):
        with patch("tools._subproc.subprocess.run") as mock_run:
            mock_run.return_value = MagicMock(returncode=1, stdout="boom")
            assert run_tool("stock_data.py", ["quote", "600519"], parse_json=False) is None


class TestFindPython:
    def test_venv_python_preferred_when_present(self, tmp_path, monkeypatch):
        venv = tmp_path / ".venv" / "bin" / "python3"
        venv.parent.mkdir(parents=True)
        venv.touch()
        monkeypatch.setattr("tools._subproc.TOOLS_DIR", str(tmp_path / "tools"))
        assert find_python() == str(venv)

    def test_falls_back_to_sys_executable(self, tmp_path, monkeypatch):
        monkeypatch.setattr("tools._subproc.TOOLS_DIR", str(tmp_path / "tools"))
        assert find_python() == sys.executable

    def test_windows_venv_layout_preferred_when_present(self, tmp_path, monkeypatch):
        # Windows venvs ship Scripts/python.exe, not bin/python3
        monkeypatch.setattr("tools._subproc.sys.platform", "win32")
        venv = tmp_path / ".venv" / "Scripts" / "python.exe"
        venv.parent.mkdir(parents=True)
        venv.touch()
        monkeypatch.setattr("tools._subproc.TOOLS_DIR", str(tmp_path / "tools"))
        assert find_python() == str(venv)


@pytest.mark.parametrize("parse_json", [True, False])
def test_preserve_structured_failure_without_leaking_key(parse_json):
    import json

    with patch("tools._subproc.subprocess.run") as call:
        call.return_value = MagicMock(returncode=1, stdout='{"error":"unavailable?token=private"}')
        result = run_tool("stock_data.py", ["quote", "AAPL"], parse_json=parse_json, preserve_errors=True)
    payload = result if parse_json else json.loads(result)
    assert payload["error"] == "unavailable?token=***"


@pytest.mark.parametrize("stdout,code", [("", "empty_output"), ("oops", "invalid_json")])
def test_preserve_invalid_output_reason(stdout, code):
    with patch("tools._subproc.subprocess.run", return_value=MagicMock(returncode=0, stdout=stdout)):
        assert run_tool("stock_data.py", ["quote", "AAPL"], preserve_errors=True)["error_code"] == code


def test_preserve_timeout_reason():
    with patch("tools._subproc.subprocess.run", side_effect=subprocess.TimeoutExpired(cmd="secret", timeout=2)):
        assert run_tool("stock_data.py", ["quote", "AAPL"], timeout=2, preserve_errors=True) == {
            "error": "Command timed out after 2s",
            "error_code": "timeout",
        }


def test_nested_screen_budgets_leave_time_to_finish():
    from tools._subproc import command_timeout

    assert command_timeout("stock_data.py", ["market_snapshot"]) == 240
    assert command_timeout("screener.py", ["screen"]) == 1830
    assert command_timeout("sec_edgar.py", ["holdings"]) == 300
    assert command_timeout("stock_data.py", ["quote"]) == 120


def test_default_subprocess_budget_comes_from_command_table():
    with patch("tools._subproc.subprocess.run", return_value=MagicMock(returncode=0, stdout="{}")) as call:
        run_tool("stock_data.py", ["quote", "600519"])
        assert call.call_args.kwargs["timeout"] == 120
        run_tool("stock_data.py", ["market_snapshot", "--market", "A"])
        assert call.call_args.kwargs["timeout"] == 240


def test_composite_commands_have_room_for_nested_collectors():
    from tools._subproc import command_timeout

    leaf = command_timeout("stock_data.py", ["kline"])
    technical = command_timeout("technical.py", ["analyze"])
    assert technical > leaf
    assert command_timeout("market_regime.py", ["detect"]) > 2 * leaf
    assert command_timeout("backtest.py", ["run"]) > 2 * leaf
    assert command_timeout("risk_screening.py", ["screen"]) > leaf + technical + 25 + leaf


@pytest.mark.parametrize("count,workers", [(1, 3), (7, 3), (20, 1)])
def test_batch_budgets_cover_all_worker_waves(count, workers):
    from tools._subproc import command_timeout

    symbols = ",".join(["600519"] * count)
    waves = (count + workers - 1) // workers
    argv = ["analyze", symbols, "--workers", str(workers)]
    assert command_timeout("watchlist.py", argv) > waves * command_timeout("risk_screening.py", ["screen"])
    context = command_timeout("watchlist_context.py", ["build", *argv[1:], "--include-market-review"])
    anomaly_waves = (count + min(workers * 2, 6) - 1) // min(workers * 2, 6)
    assert context > command_timeout("watchlist.py", argv) + anomaly_waves * 390 + 3 * 300


@pytest.mark.parametrize("top", [1, 20, 100])
def test_screen_budget_covers_sequential_enrichment_waves(top):
    from tools._subproc import command_timeout

    waves = (top + 5) // 6
    assert command_timeout("screener.py", ["screen", "--top", str(top)]) > 240 + 120 + waves * 3 * 120


def test_all_market_reviews_cover_three_sequential_markets():
    from tools._subproc import command_timeout

    single = command_timeout("market_review.py", ["review"])
    assert single > command_timeout("market_regime.py", ["detect"])
    assert command_timeout("market_review.py", ["review", "--market", "all"]) > 3 * single


def test_python_and_host_batch_budgets_match():
    import json
    from pathlib import Path

    from tools._subproc import command_timeout

    cases = (
        [["screener.py", ["screen", "--top", str(top)]] for top in [1, 20, 100]]
        + [
            [script, [command, "AAPL,600519,0700.HK,,MSFT", "--workers", str(workers), "--include-market-review"]]
            for script, command in [("watchlist.py", "analyze"), ("watchlist_context.py", "build")]
            for workers in [1, 3, 10]
        ]
        + [
            ["market_review.py", ["review", "--market", "all"]],
            ["technical.py", ["analyze", "AAPL", "--periods", "daily,weekly,monthly"]],
            ["technical.py", ["analyze", "AAPL", "--periods", "weekly"]],
            ["technical.py", ["analyze", "AAPL", "--period", "monthly", "--periods", "daily,weekly"]],
            ["screener.py", ["screen", "--top", "invalid"]],
            ["watchlist.py", ["analyze", "", "--workers", "0"]],
        ]
    )
    result = subprocess.run(
        [
            "node",
            "--input-type=module",
            "-e",
            'import {commandTimeout} from "./scripts/cli-timeout.mjs";'
            "process.stdout.write(JSON.stringify(JSON.parse(process.argv[1]).map(([script,args]) => commandTimeout(script,args))));",
            json.dumps(cases),
        ],
        cwd=Path(__file__).resolve().parents[1],
        capture_output=True,
        text=True,
        check=True,
    )
    assert json.loads(result.stdout) == [command_timeout(script, argv) * 1000 + 30000 for script, argv in cases]


def test_alert_budget_covers_risk_and_anomaly_children():
    from tools._subproc import command_timeout

    assert command_timeout("alert_rules.py", ["check"]) > max(
        command_timeout("risk_screening.py", ["screen"]), command_timeout("anomaly_detect.py", ["detect"])
    )


@pytest.mark.parametrize(
    "argv,count",
    [
        (["analyze", "AAPL", "--periods", "weekly"], 2),
        (["analyze", "AAPL", "--period", "monthly", "--periods", "daily,weekly"], 3),
        (["analyze", "AAPL", "--periods", "daily,daily"], 1),
    ],
)
def test_technical_budget_includes_primary_period(argv, count):
    from tools._subproc import command_timeout

    assert command_timeout("technical.py", argv) >= count * 150


def test_error_message_scrubs_secrets_and_bounds_provider_text():
    from tools._subproc import error_message

    message = error_message(ValueError("GET /q?token=SECRET123&x=1 " + "<html>" * 200))
    assert "SECRET123" not in message
    assert len(message) == 300


def test_article_errors_do_not_leak_tokens():
    from tools.search_intel import extract_article

    article = MagicMock(side_effect=Exception("Max retries exceeded with url: /a?api_key=SECRET123"))
    with patch.dict(sys.modules, {"newspaper": MagicMock(Article=article)}):
        assert "SECRET123" not in extract_article("https://example.com/a")["error"]


@pytest.mark.skipif(sys.platform == "win32", reason="os.kill(pid, 0) terminates processes on Windows")
def test_run_tree_timeout_kills_grandchildren(tmp_path):
    import os
    import time

    from tools._subproc import run_tree

    pid_file = tmp_path / "child.pid"
    parent = (
        "import pathlib, subprocess, sys, time\n"
        "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])\n"
        f"pathlib.Path({str(pid_file)!r}).write_text(str(p.pid))\n"
        "time.sleep(30)\n"
    )
    with pytest.raises(subprocess.TimeoutExpired):
        run_tree([sys.executable, "-c", parent], timeout=2)
    pid = int(pid_file.read_text())
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return
        time.sleep(0.05)
    os.kill(pid, 9)
    pytest.fail("grandchild survived the timeout")


def test_http_get_reuses_thread_local_session_and_respects_monkeypatch(monkeypatch):
    import requests

    from tools import _subproc

    sessions_seen = []

    def fake_request(self, method, url, **kwargs):
        sessions_seen.append((id(self), method, url))
        return MagicMock(ok=True)

    monkeypatch.setattr(_subproc, "_http_local", _subproc.threading.local())
    monkeypatch.setattr(requests.Session, "request", fake_request)
    _subproc.http_get("https://example.invalid/a")
    _subproc.http_post("https://example.invalid/b")
    assert len(sessions_seen) == 2
    assert sessions_seen[0][0] == sessions_seen[1][0]
    assert [row[1] for row in sessions_seen] == ["get", "post"]

    # When requests.get is monkeypatched by a test, http_get delegates to the patch.
    patched = []
    monkeypatch.setattr(requests, "get", lambda url, **kw: patched.append(url) or MagicMock(ok=True))
    _subproc.http_get("https://example.invalid/c")
    assert patched == ["https://example.invalid/c"]


def test_http_get_session_does_not_persist_response_cookies(monkeypatch):
    from http.server import BaseHTTPRequestHandler, HTTPServer

    from tools import _subproc

    received_cookies = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            received_cookies.append(self.headers.get("Cookie"))
            self.send_response(200)
            self.send_header("Set-Cookie", "sid=leaked; Path=/")
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"ok")

        def log_message(self, *args):
            pass

    monkeypatch.setattr(_subproc, "_http_local", _subproc.threading.local())
    server = HTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    thread = _subproc.threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        assert _subproc.http_get(f"http://127.0.0.1:{port}/one", timeout=5).text == "ok"
        assert _subproc.http_get(f"http://127.0.0.1:{port}/two", timeout=5).text == "ok"
    finally:
        session = getattr(_subproc._http_local, "session", None)
        if session is not None:
            session.close()
        server.shutdown()
        server.server_close()
    assert received_cookies == [None, None]


def test_run_tool_fast_dispatches_stock_data_in_process(monkeypatch):
    import tools._inproc as inproc
    import tools.stock_data as sd

    monkeypatch.delenv("STOCK_SUBPROC_ONLY", raising=False)
    monkeypatch.setattr(sd, "cmd_quote", lambda args: {"symbol": args.symbol, "price": 123.45})
    with patch("tools._inproc.run_tool", side_effect=AssertionError("should not spawn subprocess")):
        result = inproc.run_tool_fast("stock_data.py", ["quote", "AAPL"])
    assert result == {"symbol": "AAPL", "price": 123.45}

    monkeypatch.setenv("STOCK_SUBPROC_ONLY", "1")
    with patch("tools._inproc.run_tool", return_value={"fallback": True}) as mock_sub:
        assert inproc.run_tool_fast("stock_data.py", ["quote", "AAPL"]) == {"fallback": True}
    mock_sub.assert_called_once()


def test_run_tool_fast_diverts_stdout_and_enforces_wall_timeout(monkeypatch, capsys):
    import threading

    import tools._inproc as inproc
    import tools.stock_data as sd

    monkeypatch.delenv("STOCK_SUBPROC_ONLY", raising=False)

    def noisy_quote(args):
        print("noisy provider stdout")
        return {"symbol": args.symbol, "price": 10.0}

    monkeypatch.setattr(sd, "cmd_quote", noisy_quote)
    assert inproc.run_tool_fast("stock_data.py", ["quote", "AAPL"]) == {"symbol": "AAPL", "price": 10.0}
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "noisy provider stdout" in captured.err

    release = threading.Event()
    finished = []

    def slow_quote(args):
        release.wait(2)
        finished.append(1)
        return {"symbol": args.symbol, "price": 10.0}

    monkeypatch.setattr(inproc, "_poisoned_by_timeout", False)
    monkeypatch.setattr(sd, "cmd_quote", slow_quote)
    try:
        assert inproc.run_tool_fast("stock_data.py", ["quote", "AAPL"], timeout=0.05) is None
        assert inproc.is_poisoned() is True
        print('{"caller": "ok"}')
        after_timeout = capsys.readouterr()
        assert after_timeout.out.strip() == '{"caller": "ok"}'
        # Once poisoned, subsequent calls fall back to killable run_tool instead of piling up in-process.
        with patch("tools._inproc.run_tool", return_value={"fallback": True}) as mock_sub:
            assert inproc.run_tool_fast("stock_data.py", ["quote", "AAPL"], timeout=0.05) == {"fallback": True}
        mock_sub.assert_called_once()
        # Reset poisoned state to verify preserve_errors timeout JSON directly.
        monkeypatch.setattr(inproc, "_poisoned_by_timeout", False)
        err = inproc.run_tool_fast("stock_data.py", ["quote", "AAPL"], timeout=0.05, preserve_errors=True)
        assert err["error_code"] == "timeout"
    finally:
        release.set()
        for _ in range(40):
            if len(finished) >= 2:
                break
            threading.Event().wait(0.02)
        monkeypatch.setattr(inproc, "_poisoned_by_timeout", False)
