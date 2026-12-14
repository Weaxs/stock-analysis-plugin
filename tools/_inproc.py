"""Thread-safe in-process dispatch for high-frequency read-only stock_data calls."""

import argparse
import contextlib
import json
import os
import subprocess
import sys
import threading
from typing import Any

import _subproc
from _subproc import command_timeout, json_safe, run_tool, scrub_secrets, socket_timeout

_INPROC_COMMANDS = frozenset(
    {
        "kline",
        "quote",
        "fund_quote",
        "market_indices",
        "sector_rankings",
        "stock_info",
        "market_stats",
    }
)

_stdout_lock = threading.Lock()
_diverted_tids: set[int] = set()
_stdout_proxy = None
_parser_lock = threading.Lock()
_cached_parser: argparse.ArgumentParser | None = None


class _ThreadAwareStdout:
    """Route stdout to stderr only for active in-process worker threads; leave caller threads untouched."""

    def __init__(self, wrapped):
        self._wrapped = wrapped

    def _target(self):
        return sys.stderr if threading.get_ident() in _diverted_tids else self._wrapped

    def write(self, data):
        return self._target().write(data)

    def flush(self):
        return self._target().flush()

    def __getattr__(self, name):
        return getattr(self._target(), name)


@contextlib.contextmanager
def _divert_stdout_to_stderr():
    """Thread-scoped stdout->stderr diversion so timed-out threads never hijack the caller's stdout."""
    global _stdout_proxy
    tid = threading.get_ident()
    with _stdout_lock:
        if not _diverted_tids:
            _stdout_proxy = _ThreadAwareStdout(sys.stdout)
            sys.stdout = _stdout_proxy
        _diverted_tids.add(tid)
    try:
        yield
    finally:
        with _stdout_lock:
            _diverted_tids.discard(tid)
            if not _diverted_tids and _stdout_proxy is not None:
                if sys.stdout is _stdout_proxy:
                    sys.stdout = _stdout_proxy._wrapped
                _stdout_proxy = None


def _load_stock_data():
    mod = sys.modules.get("tools.stock_data") or sys.modules.get("stock_data")
    if mod is not None:
        return mod
    import stock_data

    return stock_data


def _get_parser(stock_data) -> argparse.ArgumentParser:
    global _cached_parser
    with _parser_lock:
        if _cached_parser is None:
            _cached_parser = stock_data._build_parser(exit_on_error=False)
        return _cached_parser


def _dispatch_stock_data(argv: list[str], timeout: float) -> Any:
    stock_data = _load_stock_data()
    parsed = _get_parser(stock_data).parse_args(argv)
    handlers = {
        "kline": stock_data.cmd_kline,
        "quote": stock_data.cmd_quote,
        "fund_quote": stock_data.cmd_fund_quote,
        "market_indices": stock_data.cmd_market_indices,
        "sector_rankings": stock_data.cmd_sector_rankings,
        "stock_info": stock_data.cmd_stock_info,
        "market_stats": stock_data.cmd_market_stats,
    }
    box: list[Any] = []
    err_box: list[BaseException] = []

    def target() -> None:
        try:
            with _divert_stdout_to_stderr(), socket_timeout(timeout):
                box.append(json_safe(handlers[parsed.command](parsed)))
        except BaseException as exc:
            err_box.append(exc)

    worker = threading.Thread(target=target, daemon=True)
    worker.start()
    worker.join(timeout)
    if worker.is_alive():
        raise TimeoutError(f"Command timed out after {timeout}s")
    if err_box:
        raise err_box[0]
    return box[0] if box else None


def run_tool_fast(
    script: str,
    args: list,
    timeout: float | None = None,
    parse_json: bool = True,
    preserve_errors: bool = False,
):
    """Run supported stock_data commands in-process to skip Python cold-start; fall back to run_tool."""
    str_args = [str(a) for a in args]
    if (
        not getattr(_subproc.run_tool, "_stock_builtin_run_tool", False)
        or getattr(subprocess.run, "__module__", "") != "subprocess"
    ):
        return _subproc.run_tool(
            script, str_args, timeout=timeout, parse_json=parse_json, preserve_errors=preserve_errors
        )
    if (
        os.environ.get("STOCK_SUBPROC_ONLY") == "1"
        or script != "stock_data.py"
        or not str_args
        or str_args[0] not in _INPROC_COMMANDS
    ):
        return run_tool(script, str_args, timeout=timeout, parse_json=parse_json, preserve_errors=preserve_errors)

    effective_timeout = timeout if timeout is not None else command_timeout(script, str_args)
    try:
        payload = _dispatch_stock_data(str_args, effective_timeout)
    except (argparse.ArgumentError, SystemExit):
        return run_tool(script, str_args, timeout=timeout, parse_json=parse_json, preserve_errors=preserve_errors)
    except TimeoutError:
        if not preserve_errors:
            return None
        err = {"error": f"Command timed out after {effective_timeout}s", "error_code": "timeout"}
        return err if parse_json else json.dumps(err, ensure_ascii=False)
    except Exception as exc:
        if not preserve_errors:
            return None
        err = {
            "error": scrub_secrets(f"Python command failed ({type(exc).__name__})"),
            "error_code": "process_failed",
        }
        return err if parse_json else json.dumps(err, ensure_ascii=False)

    if isinstance(payload, dict) and isinstance(payload.get("error"), str):
        if not preserve_errors:
            return None
        err = {"error": scrub_secrets(payload["error"]), "error_code": payload.get("error_code", "tool_error")}
        return err if parse_json else json.dumps(err, ensure_ascii=False)
    if not parse_json:
        return json.dumps(payload, ensure_ascii=False, allow_nan=False, default=str)
    return payload
