"""Thread-safe in-process dispatch for high-frequency read-only stock_data calls."""

import argparse
import contextlib
import io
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
_thread_stdout_targets: dict[int, Any] = {}
_stdout_proxy = None
_import_lock = threading.Lock()
_parser_lock = threading.Lock()
_cached_parser: argparse.ArgumentParser | None = None
_poisoned_by_timeout = False


def is_poisoned() -> bool:
    """True when an in-process call timed out and left unfinished thread work behind."""
    return _poisoned_by_timeout


class _ThreadAwareStdout:
    """Route stdout per thread so background provider work never hijacks caller threads."""

    def __init__(self, wrapped):
        self._wrapped = wrapped

    def _target(self):
        return _thread_stdout_targets.get(threading.get_ident(), self._wrapped)

    def write(self, data):
        return self._target().write(data)

    def flush(self):
        return self._target().flush()

    def __getattr__(self, name):
        return getattr(self._target(), name)


@contextlib.contextmanager
def thread_redirect_stdout(target):
    """Thread-scoped stdout redirect that supports nesting and never affects other threads."""
    global _stdout_proxy
    tid = threading.get_ident()
    with _stdout_lock:
        if not _thread_stdout_targets:
            _stdout_proxy = _ThreadAwareStdout(sys.stdout)
            sys.stdout = _stdout_proxy
        prev = _thread_stdout_targets.get(tid)
        _thread_stdout_targets[tid] = target
    try:
        yield
    finally:
        with _stdout_lock:
            if prev is None:
                _thread_stdout_targets.pop(tid, None)
            else:
                _thread_stdout_targets[tid] = prev
            if not _thread_stdout_targets and _stdout_proxy is not None:
                if sys.stdout is _stdout_proxy:
                    sys.stdout = _stdout_proxy._wrapped
                _stdout_proxy = None


@contextlib.contextmanager
def silence_thread_stdout():
    """Drop stdout writes from the current thread only (safe under concurrent threads)."""
    with thread_redirect_stdout(io.StringIO()):
        yield


def _load_stock_data():
    with _import_lock:
        for name in ("tools.stock_data", "stock_data"):
            mod = sys.modules.get(name)
            if mod is not None and hasattr(mod, "_build_parser"):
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
    global _poisoned_by_timeout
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
            with thread_redirect_stdout(sys.stderr), socket_timeout(timeout):
                box.append(json_safe(handlers[parsed.command](parsed)))
        except BaseException as exc:
            err_box.append(exc)

    worker = threading.Thread(target=target, daemon=True)
    worker.start()
    worker.join(timeout)
    if worker.is_alive():
        _poisoned_by_timeout = True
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
        _poisoned_by_timeout
        or os.environ.get("STOCK_SUBPROC_ONLY") == "1"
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
