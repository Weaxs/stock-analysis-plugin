import base64
import contextvars
import json
import runpy
import subprocess
import sys
import tempfile
from pathlib import Path

_PACKAGE_DIR = Path(__file__).resolve().parent
# Installed wheels carry the payload in hermes/_payload; a dev checkout keeps it at the repo root.
PROJECT_ROOT = _PACKAGE_DIR / "_payload" if (_PACKAGE_DIR / "_payload").is_dir() else _PACKAGE_DIR.parent
TOOLS_DIR = PROJECT_ROOT / "tools"
# Hermes owns the top-level tools package; load our shared helper without shadowing it.
_subproc = runpy.run_path(str(TOOLS_DIR / "_subproc.py"))
command_timeout = _subproc["command_timeout"]
run_tree = _subproc["run_tree"]
terminate_tree = _subproc["terminate_tree"]
TREE_POPEN = _subproc["TREE_POPEN"]


def _find_python() -> str:
    # Windows venvs ship Scripts/python.exe (there is no python3); POSIX venvs ship bin/python3.
    if sys.platform == "win32":
        venv_python = PROJECT_ROOT / ".venv" / "Scripts" / "python.exe"
    else:
        venv_python = PROJECT_ROOT / ".venv" / "bin" / "python3"
    if venv_python.exists():
        return str(venv_python)
    # Installed wheels share the host environment, even when its venv is not activated.
    return sys.executable


def _cli_json(stdout: str, failure: str | None = None) -> str:
    # Failed, empty, or non-JSON CLI output becomes a JSON error; a CLI-provided JSON error is kept.
    try:
        payload = json.loads(stdout)
    except ValueError:
        failure = failure or (
            "Python command returned non-JSON output" if stdout.strip() else "Python command returned no JSON"
        )
    else:
        if failure is None or (isinstance(payload, dict) and isinstance(payload.get("error"), str)):
            return stdout
    return json.dumps({"error": failure})


_RUN_OVERRIDE = contextvars.ContextVar("stock_analysis_hermes_run_override", default=None)


def _run_default(script: str, argv: list) -> str:
    # argv list: 参数原样进子进程，不经 shell（Windows 同理）
    python = _find_python()
    timeout = command_timeout(script, argv) + 30
    try:
        result = run_tree([python, TOOLS_DIR / script, *map(str, argv)], timeout=timeout)
    except subprocess.TimeoutExpired:
        return json.dumps({"error": "Python command timed out"})
    except Exception:
        return json.dumps({"error": "Python command failed; check interpreter/dependencies"})
    failure = None
    if result.returncode != 0:
        failure = f"Python command failed (exit {result.returncode}); check interpreter/dependencies"
    return _cli_json(result.stdout or "", failure)


def _run(script: str, argv: list) -> str:
    override = _RUN_OVERRIDE.get()
    return (override or _run_default)(script, argv)


def get_kline(args: dict, **kwargs) -> str:
    """Relay the CLI array, including each A-share row's adjusted=qfq/none marker."""
    symbol = args["symbol"]
    period = args.get("period", "daily")
    count = args.get("count", 60)
    return _run("stock_data.py", ["kline", symbol, "--period", period, "--count", count])


def get_quote(args: dict, **kwargs) -> str:
    symbol = args["symbol"]
    return _run("stock_data.py", ["quote", symbol])


def get_fund_quote(args: dict, **kwargs) -> str:
    symbol = args["symbol"]
    return _run("stock_data.py", ["fund_quote", symbol])


def get_capital_flow(args: dict, **kwargs) -> str:
    symbol = args.get("symbol", "")
    mode = args.get("mode", "detail")
    argv = ["capital_flow"]
    if symbol:
        argv.append(symbol)
    argv += ["--mode", mode]
    return _run("stock_data.py", argv)


def get_news(args: dict, **kwargs) -> str:
    symbol = args["symbol"]
    days = args.get("days", 3)
    return _run("stock_data.py", ["news", symbol, "--days", days])


def get_financials(args: dict, **kwargs) -> str:
    symbol = args["symbol"]
    periods = args.get("periods", 1)
    argv = ["financials", symbol]
    if periods != 1:
        argv += ["--periods", periods]
    if args.get("annual"):
        argv += ["--annual"]
    if args.get("include_dcf_inputs"):
        argv += ["--include-dcf-inputs"]
    return _run("stock_data.py", argv)


def get_technical_analysis(args: dict, **kwargs) -> str:
    symbol = args["symbol"]
    period = args.get("period", "daily")
    count = args.get("count", 120)
    argv = ["analyze", symbol, "--period", period, "--count", count]
    periods = args.get("periods")
    if periods:
        argv += ["--periods", periods]
    return _run("technical.py", argv)


def analyze_pattern(args: dict, **kwargs) -> str:
    symbol = args["symbol"]
    period = args.get("period", "daily")
    days = args.get("days", 60)
    return _run("pattern.py", ["analyze", symbol, "--period", period, "--days", days])


def get_market_indices(args: dict, **kwargs) -> str:
    region = args.get("region", "cn")
    return _run("stock_data.py", ["market_indices", "--region", region])


def get_sector_rankings(args: dict, **kwargs) -> str:
    top = args.get("top", 10)
    direction = args.get("direction", "top")
    board_type = args.get("board_type", "industry")
    return _run(
        "stock_data.py",
        [
            "sector_rankings",
            "--top",
            top,
            "--direction",
            direction,
            "--board-type",
            board_type,
            "--market",
            args.get("market", "A"),
        ],
    )


def get_sector_constituents(args: dict, **kwargs) -> str:
    sector = args["sector"]
    board_type = args.get("board_type", "auto")
    return _run("stock_data.py", ["sector_constituents", sector, "--board-type", board_type])


def resolve_stock_sectors(args: dict, **kwargs) -> str:
    symbol = args["symbol"]
    return _run("stock_data.py", ["resolve_stock_sectors", symbol])


def get_stock_info(args: dict, **kwargs) -> str:
    symbol = args["symbol"]
    return _run("stock_data.py", ["stock_info", symbol])


def get_chip_distribution(args: dict, **kwargs) -> str:
    symbol = args["symbol"]
    return _run("stock_data.py", ["chip_distribution", symbol])


def get_market_stats(args: dict, **kwargs) -> str:
    return _run("stock_data.py", ["market_stats", "--market", args.get("market", "A")])


def get_limit_up_pool(args: dict, **kwargs) -> str:
    date = args.get("date", "")
    argv = ["limit_up_pool"]
    if date:
        argv += ["--date", date]
    return _run("stock_data.py", argv)


def get_dragon_tiger(args: dict, **kwargs) -> str:
    date = args.get("date", "")
    symbol = args.get("symbol", "")
    top = args.get("top", 20)
    argv = ["dragon_tiger"]
    if date:
        argv += ["--date", date]
    if symbol:
        argv += ["--symbol", symbol]
    argv += ["--top", top]
    return _run("stock_data.py", argv)


def get_hot_stocks(args: dict, **kwargs) -> str:
    top = args.get("top", 20)
    return _run("stock_data.py", ["hot_stocks", "--top", top])


def get_margin_trading(args: dict, **kwargs) -> str:
    symbol = args["symbol"]
    days = args.get("days", 10)
    argv = ["margin_trading", symbol, "--days", days]
    if args.get("include_ratio"):
        argv += ["--include-ratio"]
    return _run("stock_data.py", argv)


def get_northbound_flow(args: dict, **kwargs) -> str:
    days = args.get("days", 10)
    return _run("stock_data.py", ["northbound_flow", "--days", days])


def get_fundamental_context(args: dict, **kwargs) -> str:
    symbol = args["symbol"]
    return _run("stock_data.py", ["fundamental_context", symbol])


def screen_stocks(args: dict, **kwargs) -> str:
    market = args.get("market", "A")
    top = args.get("top", 20)
    config = args.get("config", "")
    argv = ["screen", "--market", market, "--top", top]
    if config:
        argv += ["--config", config]
    if args.get("l2"):
        argv.append("--l2")
    return _run("screener.py", argv)


def analyze_trend_strategy(args: dict, **kwargs) -> str:
    return _run_analysis("fetch", args, script="trend_strategy.py")


def run_backtest(args: dict, **kwargs) -> str:
    strategy = args["strategy"]
    symbol = args["symbol"]
    start = args.get("start", "")
    end = args.get("end", "")
    capital = args.get("capital", 1000000)
    argv = ["run", strategy, symbol]
    if start:
        argv += ["--start", start]
    if end:
        argv += ["--end", end]
    argv += ["--capital", capital]
    return _run("backtest.py", argv)


def evaluate_signal(args: dict, **kwargs) -> str:
    symbol = args["symbol"]
    signal = args["signal"]
    forward_days = args.get("forward_days", "3,5,10")
    lookback = args.get("lookback", 250)
    return _run(
        "backtest.py",
        ["evaluate_signal", symbol, signal, "--forward", forward_days, "--lookback", lookback],
    )


def resolve_stock_name(args: dict, **kwargs) -> str:
    query = args["query"]
    top = args.get("top", 5)
    return _run("name_resolver.py", ["resolve", query, "--top", top])


def check_trading_day(args: dict, **kwargs) -> str:
    market = args["market"]
    date = args.get("date", "")
    argv = ["check", market]
    if date:
        argv += ["--date", date]
    return _run("trading_calendar.py", argv)


def get_trading_days(args: dict, **kwargs) -> str:
    market = args["market"]
    direction = args.get("direction", "next")
    count = args.get("count", 5)
    date = args.get("date", "")
    argv = [direction, market, "--count", count]
    if date:
        argv += ["--date", date]
    return _run("trading_calendar.py", argv)


def get_trading_phase(args: dict, **kwargs) -> str:
    market = args["market"]
    return _run("trading_calendar.py", ["phase", market])


def calculate_ma(args: dict, **kwargs) -> str:
    symbol = args["symbol"]
    periods = args.get("periods", "5,10,20,30,60,120,250")
    kline_period = args.get("kline_period", "daily")
    return _run(
        "technical.py",
        ["calculate_ma", symbol, "--periods", periods, "--period", kline_period, "--count", 300],
    )


def get_volume_analysis(args: dict, **kwargs) -> str:
    symbol = args["symbol"]
    period = args.get("period", "daily")
    count = args.get("count", 60)
    return _run("volume_analysis.py", ["analyze", symbol, "--period", period, "--count", count])


def search_stock_news(args: dict, **kwargs) -> str:
    query = args["query"]
    count = args.get("count", 10)
    return _run("search_intel.py", ["search", query, "--count", count])


def search_comprehensive_intel(args: dict, **kwargs) -> str:
    symbol = args["symbol"]
    name = args.get("name", "")
    argv = ["comprehensive", symbol]
    if name:
        argv += ["--name", name]
    return _run("search_intel.py", argv)


def get_social_sentiment(args: dict, **kwargs) -> str:
    symbol = args["symbol"]
    return _run("search_intel.py", ["sentiment", symbol])


def get_trending_sentiment(args: dict, **kwargs) -> str:
    return _run("search_intel.py", ["trending"])


def extract_article(args: dict, **kwargs) -> str:
    url = args["url"]
    max_chars = args.get("max_chars", 3000)
    return _run("search_intel.py", ["extract", url, "--max-chars", max_chars])


def screen_risk(args: dict, **kwargs) -> str:
    symbol = args["symbol"]
    name = args.get("name", "")
    argv = ["screen", symbol]
    if name:
        argv += ["--name", name]
    return _run("risk_screening.py", argv)


def detect_market_regime(args: dict, **kwargs) -> str:
    market = args.get("market", "A")
    return _run("market_regime.py", ["detect", market])


def get_market_review(args: dict, **kwargs) -> str:
    market = args.get("market", "A")
    return _run("market_review.py", ["review", "--market", market])


def get_watchlist(args: dict, **kwargs) -> str:
    return _run("watchlist.py", ["list"])


def run_watchlist_analysis(args: dict, **kwargs) -> str:
    symbols = args["symbols"]
    workers = args.get("workers", 3)
    return _run("watchlist.py", ["analyze", symbols, "--workers", workers])


def detect_anomaly(args: dict, **kwargs) -> str:
    symbol = args["symbol"]
    return _run("anomaly_detect.py", ["detect", symbol])


def diagnose_data_sources(args: dict, **kwargs) -> str:
    market = args.get("market", "all")
    argv = ["check", "--market", market]
    if args.get("probe"):
        argv.append("--probe")
    return _run("diagnostics.py", argv)


def get_market_capabilities(args: dict, **kwargs) -> str:
    market = args.get("market")
    symbol = args.get("symbol")
    argv = ["get", "--symbol", symbol] if symbol else ["get", "--market", market or "A"]
    return _run("capabilities.py", argv)


def render_stock_report(args: dict, **kwargs) -> str:
    template = args.get("template", "full")
    extra = ["--template", template, *(["--final"] if args.get("final") else [])]
    return _run_analysis("stock", args["report"], script="report_renderer.py", extra=extra)


def render_market_report(args: dict, **kwargs) -> str:
    extra = [*(["--final"] if args.get("final") else []), *(["--save"] if args.get("save") else [])]
    return _run_analysis("market", args["report"], script="report_renderer.py", extra=extra)


def get_review_history(args: dict, **kwargs) -> str:
    limit = args.get("limit", 10)
    if type(limit) is not int and not (isinstance(limit, float) and limit.is_integer()):
        return json.dumps({"error": "limit must be an integer"})
    return _run("market_review.py", ["history", "--limit", str(int(limit))])


def build_watchlist_context(args: dict, **kwargs) -> str:
    symbols = args["symbols"]
    workers = args.get("workers", 3)
    argv = ["build", symbols, "--workers", workers]
    if args.get("include_market_review"):
        argv.append("--include-market-review")
    return _run("watchlist_context.py", argv)


def analyze_position_context(args: dict, **kwargs) -> str:
    symbol = args["symbol"]
    cost = args["cost"]
    quantity = args["quantity"]
    stop_loss = args.get("stop_loss")
    take_profit = args.get("take_profit")
    argv = ["analyze", symbol, "--cost", cost, "--quantity", quantity]
    if stop_loss is not None:
        argv += ["--stop-loss", stop_loss]
    if take_profit is not None:
        argv += ["--take-profit", take_profit]
    return _run("position_context.py", argv)


def check_alert_rules(args: dict, **kwargs) -> str:
    symbol = args["symbol"]
    rules = args["rules"]
    payload = base64.b64encode(json.dumps(rules, ensure_ascii=False).encode("utf-8")).decode("ascii")
    return _run("alert_rules.py", ["check", symbol, "--rules-b64", payload])


def record_signal(args: dict, **kwargs) -> str:
    symbol = args["symbol"]
    direction = args["direction"]
    horizon_days = args.get("horizon_days", 10)
    argv = ["record", symbol, "--direction", direction, "--horizon-days", horizon_days]
    for key, flag in (
        ("entry_price", "--entry-price"),
        ("target_price", "--target-price"),
        ("stop_price", "--stop-price"),
    ):
        if args.get(key) is not None:
            argv += [flag, args[key]]
    if args.get("source"):
        argv += ["--source", args["source"]]
    if args.get("note"):
        argv += ["--note", args["note"]]
    return _run("signal_tracker.py", argv)


def evaluate_signals(args: dict, **kwargs) -> str:
    symbol = args.get("symbol", "")
    argv = ["evaluate"]
    if symbol:
        argv += ["--symbol", symbol]
    return _run("signal_tracker.py", argv)


def get_signal_summary(args: dict, **kwargs) -> str:
    source = args.get("source", "")
    symbol = args.get("symbol", "")
    status = args.get("status", "all")
    argv = ["summary"]
    if source:
        argv += ["--source", source]
    if symbol:
        argv += ["--symbol", symbol]
    argv += ["--status", status]
    return _run("signal_tracker.py", argv)


def parse_stock_list(args: dict, **kwargs) -> str:
    text = args["text"]
    payload = base64.b64encode(str(text).encode("utf-8")).decode("ascii")
    return _run("import_parser.py", ["parse", "--text-b64", payload])


def get_valuation_history(args: dict, **kwargs) -> str:
    return _run("value_data.py", ["valuation_history", args["symbol"], "--years", args.get("years", 5)])


def get_index_valuation(args: dict, **kwargs) -> str:
    return _run("value_data.py", ["index_valuation", args["symbol"], "--years", args.get("years", 5)])


def get_cds_index(args: dict, **kwargs) -> str:
    return _run(
        "credit_data.py",
        [
            "cds_index",
            "--source",
            args.get("source", "cn"),
            "--days",
            args.get("days", 30),
            "--index",
            args.get("index", ""),
            "--tenor",
            args.get("tenor", ""),
        ],
    )


def get_macro_anchors(args: dict, **kwargs) -> str:
    days = args.get("days", 30)
    if isinstance(days, float) and days.is_integer():
        days = int(days)
    return _run("macro_data.py", ["anchors", "--group", args.get("group", "all"), "--days", days])


def analyze_intraday_t0(args: dict, **kwargs) -> str:
    return _run_analysis(args.get("mode", "analyze"), args, script="intraday_t0.py")


def get_earnings_calendar(args: dict, **kwargs) -> str:
    return _run(
        "value_data.py",
        [
            "earnings_calendar",
            "--report-date",
            args.get("report_date", ""),
            "--symbol",
            args.get("symbol", ""),
            "--top",
            args.get("top", 50),
        ],
    )


def get_shareholder_structure(args: dict, **kwargs) -> str:
    return _run(
        "value_data.py", ["shareholder_structure", args["symbol"], "--report-date", args.get("report_date", "")]
    )


def get_etf_details(args: dict, **kwargs) -> str:
    argv = ["etf_details", args["symbol"], "--benchmark", args.get("benchmark", ""), "--days", args.get("days", 60)]
    if args.get("include_full_holdings"):
        argv.append("--include-full-holdings")
    return _run("value_data.py", argv)


def get_dividends(args: dict, **kwargs) -> str:
    return _run(
        "value_data.py",
        [
            "dividends",
            "--market",
            args.get("market", "A"),
            "--symbol",
            args.get("symbol", ""),
            "--mode",
            args.get("mode", "history"),
            "--report-date",
            args.get("report_date", ""),
            "--years",
            args.get("years", 10),
            "--top",
            args.get("top", 20),
        ],
    )


def get_announcements(args: dict, **kwargs) -> str:
    return _run(
        "value_data.py",
        [
            "announcements",
            args["symbol"],
            "--category",
            args.get("category", "all"),
            "--start-date",
            args.get("start_date", ""),
            "--end-date",
            args.get("end_date", ""),
            "--top",
            args.get("top", 50),
        ],
    )


def get_us_holdings(args: dict, **kwargs) -> str:
    argv = ["holdings", args["cik"]]
    if args.get("mode"):
        argv += ["--mode", args["mode"]]
    return _run("sec_edgar.py", argv)


def get_insider_trades(args: dict, **kwargs) -> str:
    return _run(
        "sec_edgar.py", ["insider_trades", args["symbol"], "--days", args.get("days", 90), "--top", args.get("top", 10)]
    )


def _run_analysis(command: str, args: dict, *, script="stateless_analysis.py", extra=()) -> str:
    try:
        with tempfile.TemporaryDirectory(prefix="stock-analysis-") as directory:
            path = Path(directory) / "input.json"
            path.write_text(json.dumps(args, ensure_ascii=False, allow_nan=False), encoding="utf-8")
            path.chmod(0o600)
            return _run(script, [command, "--input", str(path), *extra])
    except Exception:
        return json.dumps({"error": "Analysis input transport failed"})


def compare_stocks(args: dict, **kwargs) -> str:
    return _run_analysis("peers", args)


def analyze_disclosure_changes(args: dict, **kwargs) -> str:
    return _run_analysis("disclosure", args)


def analyze_portfolio_risk(args: dict, **kwargs) -> str:
    return _run_analysis("portfolio", args)


def plan_portfolio_rebalance(args: dict, **kwargs) -> str:
    return _run_analysis("rebalance", args)


def calculate_position_size(args: dict, **kwargs) -> str:
    return _run_analysis("position_size", args)


def calculate_dcf_valuation(args: dict, **kwargs) -> str:
    return _run_analysis("dcf", args)


def analyze_event_study(args: dict, **kwargs) -> str:
    return _run_analysis("event_study", args)


def validate_backtest(args: dict, **kwargs) -> str:
    return _run_analysis("robustness", args)


def compare_analysis_snapshots(args: dict, **kwargs) -> str:
    return _run_analysis("snapshot", args)


def calculate_rotation_metrics(args: dict, **kwargs) -> str:
    return _run_analysis("analyze", args, script="sector_rotation.py")


def backtest_rotation_allocation(args: dict, **kwargs) -> str:
    return _run_analysis("backtest", args, script="sector_rotation.py")
