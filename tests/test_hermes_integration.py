"""Verify that the Hermes plugin registers all expected tools and skills."""

import ast
import json
import os
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

import hermes.tools as hermes_tools
from hermes import register
from hermes.schemas import TOOL_SCHEMAS


def test_plugin_loads_when_host_owns_tools_namespace(tmp_path):
    import sys

    host_tools = tmp_path / "tools"
    host_tools.mkdir()
    (host_tools / "__init__.py").write_text("")
    root = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        [sys.executable, "-c", f"import sys; sys.path.insert(0, {str(tmp_path)!r}); import hermes.tools"],
        cwd=root,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr


def test_smoke_hook_records_only_tool_name(tmp_path, monkeypatch):
    from tests.e2e.hermes_tool_spy import register as register_spy

    hooks = {}
    log = tmp_path / "tools.jsonl"
    monkeypatch.setenv("HERMES_SMOKE_TOOL_LOG", str(log))
    register_spy(SimpleNamespace(register_hook=lambda name, callback: hooks.update({name: callback})))
    hooks["post_tool_call"](tool_name="get_quote", args={"secret": "private"}, result='{"price":100.25}', status="ok")
    assert log.read_text() == '"get_quote"\n'


@pytest.mark.parametrize(
    ("status", "result"),
    [
        ("blocked", '{"price":100}'),
        ("error", '{"price":100}'),
        ("cancelled", '{"price":100}'),
        ("ok", '{"error":"provider unavailable"}'),
        ("ok", "invalid JSON"),
        ("ok", '{"price":null}'),
        ("ok", '{"price":true}'),
        ("ok", '{"price":0}'),
        ("ok", '{"price":NaN}'),
    ],
)
def test_smoke_hook_rejects_failed_or_unusable_quotes(tmp_path, monkeypatch, status, result):
    from tests.e2e.hermes_tool_spy import register as register_spy

    hooks = {}
    log = tmp_path / "tools.jsonl"
    monkeypatch.setenv("HERMES_SMOKE_TOOL_LOG", str(log))
    register_spy(SimpleNamespace(register_hook=lambda name, callback: hooks.update({name: callback})))
    hooks["post_tool_call"](tool_name="get_quote", status=status, result=result)
    assert not log.exists()


@pytest.mark.parametrize("name", ["render_stock_report", "render_market_report"])
@pytest.mark.parametrize("final", [False, True])
def test_report_final_flag_reaches_shared_cli(name, final, monkeypatch):
    calls = []
    payload = '{"format":"markdown","content":"# report","final":true}'
    monkeypatch.setattr(hermes_tools, "_run", lambda script, argv: calls.append((script, argv)) or payload)
    schema = next(s for s in TOOL_SCHEMAS if s["name"] == name)
    assert schema["parameters"]["properties"]["final"]["type"] == "boolean"
    assert getattr(hermes_tools, name)({"report": {}, "final": final}) == payload
    assert calls[0][0] == "report_renderer.py"
    assert ("--final" in calls[0][1]) is final


def test_technical_analysis_preserves_independent_temperature(monkeypatch):
    payload = (Path(__file__).parent / "fixtures/trend_temperature.json").read_text(encoding="utf-8")
    monkeypatch.setattr(hermes_tools, "run_tree", lambda *args, **kwargs: SimpleNamespace(returncode=0, stdout=payload))
    assert hermes_tools.get_technical_analysis({"symbol": "TEST"}) == payload
    description = next(schema["description"] for schema in TOOL_SCHEMAS if schema["name"] == "get_technical_analysis")
    assert "实验性" in description and "非星球指标" in description
    assert "validation_status=not_validated" in description and "direction" in description
    assert "trend_horizons" in description


def test_wheel_declares_all_shared_runtime_dependencies():
    root = Path(__file__).resolve().parents[1]
    from packaging.requirements import Requirement

    manifest = (root / "pyproject.toml").read_text(encoding="utf-8")
    wheel_deps = ast.literal_eval(manifest.split("dependencies = ", 1)[1].split("[project.urls]", 1)[0].strip())
    cli_deps = (root / "tools" / "requirements.txt").read_text(encoding="utf-8").splitlines()
    assert {str(Requirement(d)) for d in wheel_deps} == {
        str(Requirement(d)) for d in cli_deps if d.strip() and not d.startswith("#")
    }


EXPECTED_TOOLS = sorted(
    [
        "compare_stocks",
        "analyze_trend_strategy",
        "calculate_rotation_metrics",
        "backtest_rotation_allocation",
        "analyze_disclosure_changes",
        "analyze_portfolio_risk",
        "plan_portfolio_rebalance",
        "calculate_position_size",
        "calculate_dcf_valuation",
        "analyze_intraday_t0",
        "analyze_event_study",
        "validate_backtest",
        "compare_analysis_snapshots",
        "attribute_portfolio_return",
        "analyze_portfolio_lookthrough",
        "analyze_earnings_revisions",
        "estimate_strategy_capacity",
        "find_similar_periods",
        "evaluate_factor",
        "get_announcements",
        "get_us_holdings",
        "get_insider_trades",
        "get_valuation_history",
        "get_index_valuation",
        "get_cds_index",
        "get_macro_anchors",
        "get_earnings_calendar",
        "get_shareholder_structure",
        "get_etf_details",
        "get_dividends",
        "get_kline",
        "get_quote",
        "get_fund_quote",
        "get_capital_flow",
        "get_news",
        "get_financials",
        "get_technical_analysis",
        "analyze_pattern",
        "get_market_indices",
        "get_sector_rankings",
        "get_sector_constituents",
        "resolve_stock_sectors",
        "get_stock_info",
        "get_chip_distribution",
        "get_market_stats",
        "get_limit_up_pool",
        "get_dragon_tiger",
        "get_hot_stocks",
        "get_margin_trading",
        "get_northbound_flow",
        "get_fundamental_context",
        "screen_stocks",
        "run_backtest",
        "evaluate_signal",
        "resolve_stock_name",
        "check_trading_day",
        "get_trading_days",
        "get_trading_phase",
        "calculate_ma",
        "get_volume_analysis",
        "search_stock_news",
        "search_comprehensive_intel",
        "get_social_sentiment",
        "get_trending_sentiment",
        "extract_article",
        "screen_risk",
        "detect_market_regime",
        "get_market_review",
        "get_watchlist",
        "run_watchlist_analysis",
        "detect_anomaly",
        "diagnose_data_sources",
        "get_market_capabilities",
        "render_stock_report",
        "render_market_report",
        "build_watchlist_context",
        "analyze_position_context",
        "check_alert_rules",
        "record_signal",
        "evaluate_signals",
        "get_signal_summary",
        "get_review_history",
        "parse_stock_list",
    ]
)

EXPECTED_SKILLS = sorted(
    [
        "bottom-volume",
        "box-oscillation",
        "bull-trend",
        "chan-theory",
        "dragon-head",
        "emotion-cycle",
        "event-driven",
        "expectation-repricing",
        "growth-quality",
        "hot-theme",
        "ma-crossover",
        "market-review",
        "one-yang-three-yin",
        "sector-rotation",
        "shrink-pullback",
        "intraday-support-t0",
        "stock-analysis",
        "stock-screener",
        "strategy-backtest",
        "volume-breakout",
        "wave-theory",
        "wisburg-research",
        "watchlist-digest",
        "thesis-review",
        "bear-case",
        "event-agenda",
        "paper-trading",
    ]
)


class MockCtx:
    def __init__(self):
        self.tools = []
        self.skills = []

    def register_tool(self, name, toolset, schema, handler):
        self.tools.append({"name": name, "toolset": toolset, "schema": schema, "handler": handler})

    def register_skill(self, name, path):
        self.skills.append({"name": name, "path": path})


def _make_ctx():
    ctx = MockCtx()
    register(ctx)
    return ctx


def test_fund_quote_schema_and_cli_dispatch(monkeypatch):
    schema = next((row for row in TOOL_SCHEMAS if row["name"] == "get_fund_quote"), None)
    assert schema is not None, "get_fund_quote: not registered"
    if schema is None:
        return
    assert list(schema["parameters"]["properties"]) == ["symbol"]
    assert schema["parameters"]["required"] == ["symbol"]
    assert schema["parameters"]["properties"]["symbol"]["type"] == "string"
    for term in [
        "nav",
        "已披露日终净值",
        "非实时价",
        "accumulated_nav",
        "change_pct",
        "nav_date",
        "estimated_nav",
        "null",
        "QDII",
        "1-2 交易日",
    ]:
        assert term in schema["description"], f"get_fund_quote: description missing {term}"
    quote_description = next(row["description"] for row in TOOL_SCHEMAS if row["name"] == "get_quote")
    for term in [
        "get_fund_quote",
        "TIAAxxxxxx",
        "投顾组合",
        "无统一净值",
        "official_disclosures",
        "partial",
        "advisor_org",
        "search_partial",
    ]:
        assert term in quote_description, f"get_quote: description missing {term}"
    handler = getattr(hermes_tools, "get_fund_quote", None)
    assert callable(handler), "get_fund_quote: handler missing"
    if not callable(handler):
        return
    calls = []
    monkeypatch.setattr(hermes_tools, "_run", lambda script, argv: calls.append((script, argv)) or "{}")
    assert handler({"symbol": "018147"}) == "{}"
    assert calls == [("stock_data.py", ["fund_quote", "018147"])]


def test_tools_match_expected():
    ctx = _make_ctx()
    tool_names = sorted(t["name"] for t in ctx.tools)
    assert tool_names == EXPECTED_TOOLS


def test_plugin_yaml_tools_match_schemas():
    """hermes/plugin.yaml's provides_tools is what the Hermes host advertises; it must
    list exactly the TOOL_SCHEMAS names or the manifest silently desyncs from the adapter."""
    manifest_path = Path(__file__).resolve().parent.parent / "hermes" / "plugin.yaml"
    manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
    yaml_tools = set(manifest["provides_tools"])
    schema_tools = {schema["name"] for schema in TOOL_SCHEMAS}
    missing = sorted(schema_tools - yaml_tools)
    extra = sorted(yaml_tools - schema_tools)
    assert not missing and not extra, f"plugin.yaml provides_tools out of sync: missing={missing} extra={extra}"


def test_tool_schemas_valid():
    ctx = _make_ctx()
    for tool in ctx.tools:
        assert tool["toolset"] == "stock-analysis", f"{tool['name']}: wrong toolset"
        schema = tool["schema"]
        assert "name" in schema, f"{tool['name']}: schema missing name"
        assert "description" in schema, f"{tool['name']}: schema missing description"
        assert "parameters" in schema, f"{tool['name']}: schema missing parameters"
        assert schema["parameters"]["type"] == "object", f"{tool['name']}: parameters.type != object"
        assert callable(tool["handler"]), f"{tool['name']}: handler not callable"


def test_stateless_inputs_reach_cli_and_transport_is_removed(monkeypatch):
    fixtures = json.loads((Path(__file__).parent / "fixtures/stateless_analysis.json").read_text(encoding="utf-8"))
    captured = []

    def execute(script, argv):
        path = Path(argv[2])
        captured.append((script, argv[0], path, json.loads(path.read_text(encoding="utf-8"))))
        return '{"ok":true}'

    monkeypatch.setattr(hermes_tools, "_run", execute)
    for name, fixture in fixtures.items():
        result = getattr(hermes_tools, name)(fixture["args"])
        script, command, path, payload = captured[-1]
        assert script == "stateless_analysis.py"
        assert command == fixture["command"]
        assert payload == fixture["args"]
        assert not path.exists()
        assert json.loads(result) == {"ok": True}


def test_stateless_transport_removed_after_failure(monkeypatch):
    paths = []

    def execute(script, argv):
        paths.append(Path(argv[2]))
        raise RuntimeError("private input must not be echoed")

    monkeypatch.setattr(hermes_tools, "_run", execute)
    result = hermes_tools.compare_analysis_snapshots({"previous": {}, "current": {}})
    assert "error" in json.loads(result)
    assert "private input" not in result
    assert not paths[0].exists()


def test_skills_match_expected():
    ctx = _make_ctx()
    skill_names = sorted(s["name"] for s in ctx.skills)
    assert skill_names == EXPECTED_SKILLS


def test_skill_files_exist():
    ctx = _make_ctx()
    for skill in ctx.skills:
        assert os.path.isfile(skill["path"]), f"SKILL.md not found: {skill['path']}"


class TestRunArgv:
    """_run spawns argv lists without a shell, so tool input reaches the CLI
    verbatim and is never shell-interpreted (injection-safe on POSIX and Windows)."""

    @pytest.fixture
    def captured(self, monkeypatch):
        calls = []

        def fake_run(cmd, **kwargs):
            calls.append({"cmd": cmd, "kwargs": kwargs})
            return subprocess.CompletedProcess(cmd, 0, stdout="{}", stderr="")

        monkeypatch.setattr(hermes_tools, "run_tree", fake_run)
        return calls

    def test_malicious_input_is_single_argv_element(self, captured):
        payload = "'; echo PWNED #"
        hermes_tools.get_quote({"symbol": payload})
        cmd, kwargs = captured[0]["cmd"], captured[0]["kwargs"]
        assert isinstance(cmd, list)
        assert not kwargs.get("shell", False)  # no shell (subprocess default) — nothing interprets metacharacters
        assert cmd.count(payload) == 1  # verbatim, one element — not embedded in a shell string

    def test_numeric_args_are_stringified(self, captured):
        hermes_tools.get_kline({"symbol": "600519", "count": 60})
        cmd = captured[0]["cmd"]
        assert all(isinstance(a, str) for a in cmd[2:])  # cmd[0] = python, cmd[1] = script Path
        assert cmd[-2:] == ["--count", "60"]

    def test_optional_args_appended_only_when_set(self, captured):
        hermes_tools.analyze_position_context({"symbol": "600519", "cost": 1800, "quantity": 100, "stop_loss": 1700})
        cmd = captured[0]["cmd"]
        sl = cmd.index("--stop-loss")
        assert cmd[sl + 1] == "1700"
        assert "--take-profit" not in cmd

    def test_error_contract_preserved(self, monkeypatch):
        monkeypatch.setattr(
            hermes_tools,
            "run_tree",
            lambda cmd, **kwargs: subprocess.CompletedProcess(cmd, 1, stdout="", stderr="boom"),
        )
        assert "Python command failed" in json.loads(hermes_tools.get_quote({"symbol": "X"}))["error"]
        assert "boom" not in hermes_tools.get_quote({"symbol": "X"})

        def timeout(cmd, **kwargs):
            raise subprocess.TimeoutExpired(cmd, 120)

        monkeypatch.setattr(hermes_tools, "run_tree", timeout)
        assert "timed out" in json.loads(hermes_tools.get_quote({"symbol": "X"}))["error"]


@pytest.mark.parametrize(
    "name,args,command",
    [
        ("get_valuation_history", {"symbol": "600519"}, "valuation_history"),
        ("get_index_valuation", {"symbol": "000300"}, "index_valuation"),
        ("get_earnings_calendar", {"report_date": "2026-09-30"}, "earnings_calendar"),
        ("get_shareholder_structure", {"symbol": "0700.HK"}, "shareholder_structure"),
        ("get_etf_details", {"symbol": "510300", "benchmark": "sh000300"}, "etf_details"),
        ("get_dividends", {"mode": "ranking"}, "dividends"),
    ],
)
def test_value_cli_dispatch(monkeypatch, name, args, command):
    calls = []
    monkeypatch.setattr(hermes_tools, "_run", lambda script, argv: calls.append((script, argv)) or "{}")
    getattr(hermes_tools, name)(args)
    assert calls[0][0] == "value_data.py"
    assert calls[0][1][0] == command


def test_cds_index_dispatch(monkeypatch):
    calls = []
    monkeypatch.setattr(hermes_tools, "_run", lambda script, argv: calls.append((script, argv)) or "{}")
    hermes_tools.get_cds_index({"source": "cn", "days": 60, "index": "民企", "tenor": "1Y"})
    assert calls == [
        ("credit_data.py", ["cds_index", "--source", "cn", "--days", 60, "--index", "民企", "--tenor", "1Y"])
    ]


def test_financial_and_margin_flags(monkeypatch):
    calls = []
    monkeypatch.setattr(hermes_tools, "_run", lambda script, argv: calls.append(argv) or "{}")
    hermes_tools.get_financials({"symbol": "600519", "periods": 10, "annual": True})
    assert "--annual" in calls[-1]
    hermes_tools.get_margin_trading({"symbol": "600519", "include_ratio": True})
    assert "--include-ratio" in calls[-1]


def test_invalid_financial_periods_are_forwarded_for_core_validation(monkeypatch):
    calls = []
    monkeypatch.setattr(hermes_tools, "_run", lambda script, argv: calls.append(argv) or "{}")
    hermes_tools.get_financials({"symbol": "600519", "periods": 0})
    assert calls[-1] == ["financials", "600519", "--periods", 0]


def test_hk_calendar_and_dividend_market_dispatch(monkeypatch):
    calls = []
    monkeypatch.setattr(hermes_tools, "_run", lambda script, argv: calls.append(argv) or "{}")
    hermes_tools.get_dividends({"mode": "ranking", "market": "HK"})
    assert calls[-1][calls[-1].index("--market") + 1] == "HK"
    hermes_tools.get_earnings_calendar({"symbol": "0700.HK"})
    assert calls[-1][calls[-1].index("--report-date") + 1] == ""
    schema = next(s for s in TOOL_SCHEMAS if s["name"] == "get_earnings_calendar")
    assert "report_date" not in schema["parameters"].get("required", [])


def test_full_disclosed_equities_flag_is_opt_in(monkeypatch):
    calls = []
    monkeypatch.setattr(hermes_tools, "_run", lambda script, argv: calls.append(argv) or "{}")
    hermes_tools.get_etf_details({"symbol": "510300", "include_full_holdings": True})
    assert "--include-full-holdings" in calls[-1]
    hermes_tools.get_etf_details({"symbol": "510300"})
    assert "--include-full-holdings" not in calls[-1]


@pytest.mark.parametrize(
    "name,args,script,argv",
    [
        (
            "get_announcements",
            {
                "symbol": "600519",
                "category": "inquiry",
                "start_date": "2026-01-01",
                "end_date": "2026-10-01",
                "top": 80,
            },
            "value_data.py",
            [
                "announcements",
                "600519",
                "--category",
                "inquiry",
                "--start-date",
                "2026-01-01",
                "--end-date",
                "2026-10-01",
                "--top",
                80,
            ],
        ),
        ("get_us_holdings", {"cik": "0001067983"}, "sec_edgar.py", ["holdings", "0001067983"]),
        (
            "get_insider_trades",
            {"symbol": "AAPL", "days": 30, "top": 2},
            "sec_edgar.py",
            ["insider_trades", "AAPL", "--days", 30, "--top", 2],
        ),
    ],
)
def test_disclosure_cli_dispatch(monkeypatch, name, args, script, argv):
    calls = []
    monkeypatch.setattr(hermes_tools, "_run", lambda script, argv: calls.append((script, argv)) or "{}")
    getattr(hermes_tools, name)(args)
    assert calls == [(script, argv)]


def test_disclosure_error_json_reaches_hermes(monkeypatch):
    payload = '{"error": "Set SEC_USER_AGENT to your application name and real contact email"}'
    monkeypatch.setattr(
        hermes_tools,
        "run_tree",
        lambda cmd, **kwargs: subprocess.CompletedProcess(cmd, 1, stdout=payload, stderr=""),
    )
    assert hermes_tools.get_us_holdings({"cik": "1067983"}) == payload


def test_issuer_holdings_mode_is_forwarded(monkeypatch):
    calls = []
    monkeypatch.setattr(hermes_tools, "_run", lambda script, argv: calls.append((script, argv)) or "{}")
    hermes_tools.get_us_holdings({"cik": "0000320193", "mode": "issuer"})
    assert calls == [("sec_edgar.py", ["holdings", "0000320193", "--mode", "issuer"])]


def test_cold_issuer_lookup_has_time_for_valid_200_second_download(monkeypatch):
    def run(cmd, **kwargs):
        if kwargs["timeout"] < 200:
            raise subprocess.TimeoutExpired(cmd, kwargs["timeout"])
        return subprocess.CompletedProcess(cmd, 0, stdout='{"query_type":"issuer","institutions":[]}', stderr="")

    monkeypatch.setattr(hermes_tools, "run_tree", run)
    result = json.loads(hermes_tools.get_us_holdings({"cik": "320193", "mode": "issuer"}))
    assert result["query_type"] == "issuer"


@pytest.mark.parametrize(
    "script,argv,expected",
    [
        ("stock_data.py", ["quote", "600519"], 150),
        ("screener.py", ["screen"], 1860),
        ("sec_edgar.py", ["holdings", "320193"], 330),
    ],
)
def test_host_budgets_and_evidence_relay(monkeypatch, script, argv, expected):
    payload = '{"source":"fixture","price":100,"fetched_at":"2026-10-14T00:00:00+00:00","data_as_of":null}'

    def run(command, **kwargs):
        assert kwargs["timeout"] == expected
        return subprocess.CompletedProcess(command, 0, stdout=payload, stderr="")

    monkeypatch.setattr(hermes_tools, "run_tree", run)
    assert hermes_tools._run(script, argv) == payload


def test_monthly_trend_native_request_real_cli_roundtrip():
    result = json.loads(hermes_tools.analyze_trend_strategy({"symbols": ["600036", "AAPL"]}))
    assert result["error_code"] == "invalid_request"
    schema = next(row for row in TOOL_SCHEMAS if row["name"] == "analyze_trend_strategy")
    assert schema["parameters"]["required"] == ["symbols"]
    assert "input_file" not in schema["parameters"]["properties"]
    assert "not_validated" in schema["description"]


def test_monthly_trend_native_request_transport_is_removed(monkeypatch):
    seen = []
    payload = {"symbols": ["AAPL", "MSFT"], "held_symbols": ["AAPL"]}

    def run(script, argv):
        path = Path(argv[-1])
        seen.append(path)
        assert script == "trend_strategy.py" and argv[:2] == ["fetch", "--input"]
        assert json.loads(path.read_text()) == payload
        return '{"transport":"ok"}'

    monkeypatch.setattr(hermes_tools, "_run", run)
    assert json.loads(hermes_tools.analyze_trend_strategy(payload)) == {"transport": "ok"}
    assert not seen[0].exists()


def test_installed_plugin_uses_host_interpreter_without_activation(monkeypatch, tmp_path):
    import sys

    monkeypatch.setattr(hermes_tools, "PROJECT_ROOT", tmp_path)
    calls = []
    monkeypatch.setattr(
        hermes_tools,
        "run_tree",
        lambda argv, **kwargs: calls.append(argv) or SimpleNamespace(returncode=0, stdout='{"price":10}'),
    )
    assert json.loads(hermes_tools.get_quote({"symbol": "AAPL"}))["price"] == 10
    assert calls[0][0] == sys.executable


@pytest.mark.parametrize("name", ["render_stock_report", "render_market_report"])
def test_large_report_travels_through_temp_file(monkeypatch, name):
    report = {"stock_name": "贵州茅台", "summary": "长" * 16000}
    captured = []

    def execute(script, argv):
        path = Path(argv[argv.index("--input") + 1])
        captured.append((script, argv, path, json.loads(path.read_text(encoding="utf-8"))))
        return "{}"

    monkeypatch.setattr(hermes_tools, "_run", execute)
    handler = next(t["handler"] for t in _make_ctx().tools if t["name"] == name)
    handler({"report": report, "final": None, "template": None, "save": None})
    script, argv, path, payload = captured[-1]
    assert script == "report_renderer.py"
    assert "--input-b64" not in argv and len(" ".join(map(str, argv))) < 1000
    assert payload == report
    assert not path.exists()
    assert "--final" not in argv and "--save" not in argv
    if name == "render_stock_report":
        assert argv[argv.index("--template") + 1] == "full"


def test_registered_handler_drops_null_args(monkeypatch):
    calls = []
    monkeypatch.setattr(hermes_tools, "_run", lambda script, argv: calls.append(argv) or "{}")
    handler = next(t["handler"] for t in _make_ctx().tools if t["name"] == "get_kline")
    handler({"symbol": "600519", "period": None, "count": None})
    assert calls[-1] == ["kline", "600519", "--period", "daily", "--count", "60"]


@pytest.mark.parametrize(
    ("code", "stdout", "error"),
    [
        (2, '{"error": "symbol not found"}', "symbol not found"),
        (2, "{}", "Python command failed (exit 2); check interpreter/dependencies"),
        (0, "Traceback: boom", "Python command returned non-JSON output"),
        (0, "", "Python command returned no JSON"),
    ],
)
def test_run_failure_contract(monkeypatch, code, stdout, error):
    monkeypatch.setattr(
        hermes_tools,
        "run_tree",
        lambda cmd, **kwargs: subprocess.CompletedProcess(cmd, code, stdout=stdout, stderr="secret"),
    )
    assert json.loads(hermes_tools.get_quote({"symbol": "X"}))["error"] == error


def test_research_symbol_inputs_via_hermes(tmp_path, monkeypatch):
    import shutil

    for file in (
        "stateless_analysis.py",
        *(p.name for p in hermes_tools.TOOLS_DIR.glob("_research_*.py")),
        "_subproc.py",
        "_stock_codes.py",
        "_price_data.py",
        "_data_quality.py",
        "cli_budgets.json",
    ):
        shutil.copy(hermes_tools.TOOLS_DIR / file, tmp_path)
    (tmp_path / "_inproc.py").write_text(
        """def run_tool_fast(script, args, **kwargs):
    assert script == "stock_data.py" and args[0] == "kline"
    symbol = args[1]
    assert symbol in ("AAPL", "MSFT", "0700.HK", "^HSI")
    basis = "none" if symbol == "^HSI" else "qfq"
    return [{"date": f"2026-01-{i:02}", "close": i if symbol == "AAPL" else 1,
             "adjusted": basis} for i in range(1, 13)]
""",
        encoding="utf-8",
    )
    monkeypatch.setattr(hermes_tools, "TOOLS_DIR", tmp_path)
    dates = {"start_date": "2026-01-01", "end_date": "2026-01-11"}
    r = json.loads(
        hermes_tools.evaluate_factor(
            dict(dates, symbols=["AAPL", "MSFT"], lookback=1, horizon=2, groups=2, factor="momentum")
        )
    )
    assert r["mean_rank_ic"] == pytest.approx(1) and r["rank_ic_samples"] == 4
    r = json.loads(hermes_tools.find_similar_periods(dict(dates, symbol="MSFT", window=2, horizon=1)))
    assert r["query_end"] == dates["end_date"] and len(r["matches"]) == 2
    event = dict(dates, symbol="0700.HK", benchmark="^HSI", event_dates=["2026-01-05"])
    result = json.loads(hermes_tools.analyze_event_study(event))
    assert result["price_basis"] == "stock:qfq; benchmark:none"
    assert result["data_coverage"]["stock"]["actual_end"] == dates["end_date"]
    assert any("0700.HK=qfq" in w and "^HSI=none" in w for w in result["warnings"])
    assert "error" in json.loads(hermes_tools.analyze_event_study(dict(event, symbol="AAPL")))


def test_optional_financial_analysis_real_cli_roundtrip():
    fixtures = json.loads((Path(__file__).parent / "fixtures/stateless_analysis.json").read_text(encoding="utf-8"))
    dcf = fixtures["calculate_dcf_valuation"]["args"]
    assert "reverse_dcf" not in json.loads(hermes_tools.calculate_dcf_valuation(dcf))
    reverse = json.loads(hermes_tools.calculate_dcf_valuation(dict(dcf, reverse=True)))
    assert reverse["reverse_dcf"]["status"] == "unique"

    docs = fixtures["analyze_disclosure_changes"]["args"]
    assert "financial_quality" not in json.loads(hermes_tools.analyze_disclosure_changes(docs))
    docs["current"]["metrics"] = [
        dict(name=k, value=v, unit="CNY", basis="annual") for k, v in (("net_income", 10), ("operating_cash_flow", 8))
    ]
    result = json.loads(hermes_tools.analyze_disclosure_changes(dict(docs, financial_quality=True)))
    assert result["financial_quality"]["cash_conversion"] == 0.8

    estimates = fixtures["analyze_earnings_revisions"]["args"]
    assert json.loads(hermes_tools.analyze_earnings_revisions(estimates))["eps_change"] == 1
    base = dict(symbol="AAPL", period="FY2025", currency="USD", basis="GAAP diluted")
    result = json.loads(
        hermes_tools.analyze_earnings_revisions(
            dict(
                period="FY2025",
                currency="USD",
                mode="surprise",
                previous=dict(base, kind="consensus", source="archive", date="2025-10-01", eps=2),
                current=dict(base, kind="actual", source="filing", date="2025-10-02", eps=3),
            )
        )
    )
    assert result["eps"]["surprise_pct"] == 50


def test_consensus_real_financials_cli(tmp_path, monkeypatch):
    monkeypatch.setenv("STOCK_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("PYTHONPATH", str(tmp_path))
    monkeypatch.delenv("FISCAL_API_KEY", raising=False)
    (tmp_path / "yfinance.py").write_text("""
import pandas as pd
class Ticker:
    def __init__(self, symbol):
        self.info={"shortName":"Example","currency":"USD"}
    earnings_estimate=pd.DataFrame([{"avg":-1.23456,"numberOfAnalysts":7,"currency":"USD","methodology":"gaap"},
                                    {"avg":float("nan")}],index=["0q","+1q"])
    eps_trend=pd.DataFrame([{"30daysAgo":-2}],index=["0q"])
    @property
    def revenue_estimate(self):
        raise RuntimeError("private-provider-error")
""")
    args = {"symbol": "AAPL"}
    base = json.loads(hermes_tools.get_financials(args))
    assert base["name"] == "Example" and "consensus" not in base
    result = json.loads(hermes_tools.get_financials(dict(args, include_consensus=True)))
    data = result["consensus"]
    assert len(data["estimates"]) == 1
    row = data["estimates"][0]
    assert (row["source"], row["period"], row["metric"], row["mean"], row["count"]) == (
        "yfinance",
        "0q",
        "eps",
        -1.23456,
        7,
    )
    assert row["as_of"] is None and row["trend"]["30daysAgo"] == -2
    assert data["warnings"] and "private-provider-error" not in str(result)


def test_consensus_cutoff_real_cli(tmp_path, monkeypatch):
    monkeypatch.setenv("STOCK_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("PYTHONPATH", str(tmp_path))
    monkeypatch.setenv("FISCAL_API_KEY", "fixture-key")
    (tmp_path / "yfinance.py").write_text("""
class Ticker:
    def __init__(self,symbol):
        self.info={"shortName":"Example","exchange":"NMS"}
""")
    (tmp_path / "requests.py").write_text("""
class Response:
    def raise_for_status(self): pass
    def json(self):
        return {"companyKey":"NASDAQ_AAPL","currency":"USD","epsBasis":"adjusted","history":[
          dict(periodId="1_Quarterly_2025-09-27",metricId="analyst_eps",asOf=d,mean=v,numEstimates=3)
          for d,v in [("2025-10-31",9),("2025-10-28",2),("2025-10-01",1)]]}
def get(url,params,headers,**kwargs):
    assert params["ticker"]=="AAPL" and params["history"]=="true"
    assert headers["X-Api-Key"]=="fixture-key"
    return Response()
""")
    args = dict(symbol="AAPL", consensus_as_of="2025-10-29")
    result = json.loads(hermes_tools.get_financials(args))
    rows = result["consensus"]["estimates"]
    assert [(r["as_of"], r["mean"], r["basis"]) for r in rows] == [("2025-10-28", 2, "adjusted")]
    assert "fixture-key" not in str(result)
    monkeypatch.delenv("FISCAL_API_KEY")
    result = json.loads(hermes_tools.get_financials(args))
    assert result["consensus"]["error"] and not result["consensus"]["estimates"]
    assert "error" in json.loads(hermes_tools.get_financials(dict(args, consensus_as_of="invalid")))


def test_a_consensus_history_tushare_real_cli(tmp_path, monkeypatch):
    monkeypatch.setenv("STOCK_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("PYTHONPATH", str(tmp_path))
    monkeypatch.setenv("TUSHARE_TOKEN", "fixture-token")
    monkeypatch.setenv("RQDATAC_CONF", "fixture")
    (tmp_path / "rqdatac.py").write_text("def init(**kw): raise ValueError('secret-error')\n")
    (tmp_path / "akshare.py").write_text(
        """
import pandas as pd
def stock_financial_analysis_indicator(**kwargs):
    return pd.DataFrame([{"日期":"2024-12-31"}])
""",
        encoding="utf-8",
    )
    (tmp_path / "requests.py").write_text("""
def post(url,json,timeout,**kwargs):
    assert url.startswith('https://') and json['api_name']=='report_rc'
    assert json['params']['ts_code']=='000001.SZ' and json['params']['end_date']=='20250310'
    fields=['ts_code','quarter','org_name','report_date','create_time','eps','op_rt','np']
    items=[['000001.SZ','2025Q4',org,'202503'+day,'2025-03-'+created+' 10:00:00',eps,20,-1]
           for org,day,created,eps in [('A','08','08',1),('B','09','09',4),('A','09','09',2),('C','10','11',50),('D','11','11',99)]]
    items.append(['000001.SZ','2025Q4','Late','20250310','2025-03-10T20:00:00+00:00',60,1,1])
    return type('Response',(),{'json':lambda self:dict(code=0,data=dict(fields=fields,items=items))})()
""")
    result = json.loads(hermes_tools.get_financials(dict(symbol="000001", consensus_as_of="2025-03-10")))
    data = result["consensus"]
    assert {r["metric"]: r["mean"] for r in data["estimates"]} == {"eps": 3, "revenue": 200000, "net_income": -10000}
    assert all(
        r["count"] == 2
        and r["period"] == "FY2025"
        and r["source"] == "tushare"
        and r["method"] == "reconstructed"
        and r["as_of"] == "2025-03-09"
        for r in data["estimates"]
    )
    assert data["warnings"] and "secret-error" not in str(result) and "fixture-token" not in str(result)
