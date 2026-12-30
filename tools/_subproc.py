"""Shared subprocess helper for tools that call sibling CLIs (stock_data.py etc.).

Imported flat (`from _subproc import ...`): each importer puts its own directory
on sys.path first (the `from _stock_codes import ...` precedent in anomaly_detect.py),
so this resolves both when a tool runs as a script (sys.path[0] = tools/) and when
pytest imports it as tools.*.
"""

import argparse
import contextlib
import json
import math
import os
import re
import signal
import socket
import subprocess
import sys
import threading
from pathlib import Path

TOOLS_DIR = os.path.dirname(os.path.abspath(__file__))


COMMAND_BUDGETS = json.loads((Path(TOOLS_DIR) / "cli_budgets.json").read_text(encoding="utf-8"))


class JsonArgumentParser(argparse.ArgumentParser):
    def error(self, message):
        print(json.dumps({"error": "Invalid command arguments; see --help"}))
        raise SystemExit(2)


def command_timeout(script: str, args: list) -> int:
    key = f"{Path(script).name}:{args[0] if args else ''}"
    budget = COMMAND_BUDGETS.get(key, COMMAND_BUDGETS["default"])

    def option(name, default):
        return args[args.index(name) + 1] if name in args and args.index(name) + 1 < len(args) else default

    def positive_int(value, default):
        return int(value) if str(value).isdigit() and int(value) > 0 else default

    if key == "screener.py:screen":
        top = positive_int(option("--top", 20), 20)
        workers = COMMAND_BUDGETS["l2_workers"]
        budget += math.ceil(top / workers) * COMMAND_BUDGETS["l2_batch"]
    elif key in ("watchlist.py:analyze", "watchlist_context.py:build"):
        count = len([s for s in str(args[1] if len(args) > 1 else "").split(",") if s.strip()])
        workers = positive_int(option("--workers", 3), 3)
        budget += math.ceil(count / workers) * COMMAND_BUDGETS["watchlist_item"]
        if key == "watchlist_context.py:build":
            budget += math.ceil(count / min(workers * 2, 6)) * COMMAND_BUDGETS["anomaly_detect.py:detect"]
            if "--include-market-review" in args:
                budget += 3 * COMMAND_BUDGETS["market_review.py:review"] + 30
    elif key == "market_review.py:review" and option("--market", "A") == "all":
        budget = 3 * budget + 30
    elif key == "technical.py:analyze" and "--periods" in args:
        periods = {p.strip() for p in str(option("--periods", "daily")).split(",") if p.strip()}
        budget *= len(periods | {option("--period", "daily")})
    return budget


def find_python() -> str:
    """Prefer the repo .venv interpreter; fall back to the current one.

    Windows venvs ship .venv/Scripts/python.exe (there is no python3);
    POSIX venvs ship .venv/bin/python3 — same rule as hermes' _find_python.
    """
    parts = ("Scripts", "python.exe") if sys.platform == "win32" else ("bin", "python3")
    venv = os.path.join(os.path.dirname(TOOLS_DIR), ".venv", *parts)
    return venv if os.path.exists(venv) else sys.executable


# A CLI that calls sibling CLIs must die with them: each child leads its own process group.
TREE_POPEN = (
    {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if sys.platform == "win32" else {"start_new_session": True}
)


def terminate_tree(proc) -> None:
    """Kill a TREE_POPEN child and every process it started."""
    if sys.platform == "win32":
        try:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=10,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            proc.kill()
    else:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(proc.pid, signal.SIGKILL)


def run_tree(cmd: list, *, timeout: float) -> subprocess.CompletedProcess:
    """subprocess.run(capture_output, text) whose timeout also kills grandchildren."""
    with subprocess.Popen(
        cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8", **TREE_POPEN
    ) as proc:
        try:
            stdout, stderr = proc.communicate(timeout=timeout)
        except BaseException:  # timeout or Ctrl+C: the new session no longer receives terminal signals
            terminate_tree(proc)
            proc.communicate()
            raise
    return subprocess.CompletedProcess(cmd, proc.returncode, stdout, stderr)


def run_tool(
    script: str, args: list, timeout: int | None = None, parse_json: bool = True, preserve_errors: bool = False
):
    """Run a sibling CLI; opt in to safe error data, otherwise keep the None sentinel."""

    if timeout is None:
        timeout = command_timeout(script, args)

    def failure(message, code):
        if not preserve_errors:
            return None
        payload = {"error": scrub_secrets(message), "error_code": code}
        return payload if parse_json else json.dumps(payload, ensure_ascii=False)

    try:
        # Not run_tree: a nested CLI must stay in the caller's process group so the host's tree kill reaches it.
        r = subprocess.run(
            [find_python(), os.path.join(TOOLS_DIR, script), *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=timeout,
        )
        raw = r.stdout.strip()
        if not raw:
            return failure("Python command returned no JSON", "empty_output")
        if not preserve_errors:
            return (json.loads(raw) if parse_json else raw) if r.returncode == 0 else None
        try:
            payload = json.loads(raw)
        except ValueError:
            return failure("Python command returned invalid JSON", "invalid_json")
        if isinstance(payload, dict) and isinstance(payload.get("error"), str):
            return failure(payload["error"], payload.get("error_code", "tool_error"))
        if r.returncode != 0:
            return failure(f"Python command failed (exit {r.returncode})", "process_failed")
        return payload if parse_json else raw
    except subprocess.TimeoutExpired:
        return failure(f"Command timed out after {timeout}s", "timeout")
    except Exception as exc:
        return failure(f"Python command failed ({type(exc).__name__})", "process_failed")


run_tool._stock_builtin_run_tool = True


def utf8_stdio() -> None:
    """Force UTF-8 stdio. Windows defaults stdio to a legacy code page (cp1252)
    that cannot encode the Chinese text these tools emit — call at CLI entry."""
    for s in (sys.stdout, sys.stderr):
        if hasattr(s, "reconfigure"):
            s.reconfigure(encoding="utf-8")


_timeout_lock = threading.RLock()
_active_timeouts = {}
_original_socket_timeout = None
_original_send = None


@contextlib.contextmanager
def socket_timeout(seconds: float):
    """Default socket/requests timeouts while guards are active (not a total deadline).

    Like the socket default, this is process-wide: overlapping guards use the shortest
    budget. Explicit requests timeouts still win. Restore only after the last guard exits.
    """
    try:
        import requests
    except ImportError:
        requests = None

    global _original_socket_timeout, _original_send
    token = object()
    with _timeout_lock:
        active_map = _active_timeouts
        if not active_map:
            _original_socket_timeout = socket.getdefaulttimeout()
            _original_send = requests.sessions.Session.send if requests is not None else None
            if requests is not None:
                original_send = _original_send

                def bounded_send(session, request, **kwargs):
                    with _timeout_lock:
                        if kwargs.get("timeout") is None and _active_timeouts:
                            kwargs["timeout"] = min(_active_timeouts.values())
                    return original_send(session, request, **kwargs)

                bounded_send._stock_orig_send = original_send
                requests.sessions.Session.send = bounded_send
        active_map[token] = seconds
        socket.setdefaulttimeout(min(active_map.values()))
    try:
        yield
    finally:
        with _timeout_lock:
            removed = active_map.pop(token, None)
            if removed is not None and active_map is _active_timeouts:
                if active_map:
                    socket.setdefaulttimeout(min(active_map.values()))
                else:
                    if requests is not None and _original_send is not None:
                        requests.sessions.Session.send = _original_send
                    socket.setdefaulttimeout(_original_socket_timeout)


_SECRET_PARAM_RE = re.compile(r"(?i)((?:api[_-]?key|token|secret|access[_-]?token)=)[^&\s]+")


def scrub_secrets(msg: str) -> str:
    """Error text may embed request URLs (requests connection errors) — never leak keys
    into stdout JSON."""
    return _SECRET_PARAM_RE.sub(r"\1***", msg)


def error_message(exc: BaseException, limit: int = 300) -> str:
    """Exception text for stdout JSON: secrets scrubbed, provider bodies bounded."""
    return scrub_secrets(str(exc))[:limit]


_http_local = threading.local()


def http_request(method: str, url: str, **kwargs):
    """Send an HTTP request via a thread-local requests.Session for Keep-Alive pooling.

    If a caller/test has monkeypatched `requests.<method>` or `sys.modules['requests']`,
    delegate to it so offline test stubs stay active.
    """
    import requests

    try:
        import requests.api as requests_api
    except Exception:
        requests_api = None
    fn = getattr(requests, method)
    if requests_api is None or fn is not getattr(requests_api, method, None):
        return fn(url, **kwargs)
    session = getattr(_http_local, "session", None)
    if session is None:
        from http.cookiejar import DefaultCookiePolicy

        session = requests.Session()
        # Pool TCP/TLS connections without carrying response cookies across requests.
        session.cookies.set_policy(DefaultCookiePolicy(allowed_domains=[]))
        adapter = requests.adapters.HTTPAdapter(pool_connections=16, pool_maxsize=16)
        session.mount("https://", adapter)
        session.mount("http://", adapter)
        _http_local.session = session
    return session.request(method, url, **kwargs)


def http_get(url: str, **kwargs):
    return http_request("get", url, **kwargs)


def http_post(url: str, **kwargs):
    return http_request("post", url, **kwargs)


def finite_float(value) -> float | None:
    """Convert value to a finite float, returning None for bool/null/non-numeric/NaN/Inf."""
    if value is None or isinstance(value, bool):
        return None
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if math.isfinite(out) else None


def first_finite(*values) -> float | None:
    """Return the first finite numeric value (preserving 0.0 unlike `a or b`)."""
    for value in values:
        num = finite_float(value)
        if num is not None:
            return num
    return None


def json_safe(obj):
    """Replace non-finite floats (inf/-inf/nan, e.g. an all-flat P&L profit_loss_ratio)
    with None so json.dumps never emits the non-standard Infinity/NaN tokens that
    break strict JSON.parse hosts."""
    if isinstance(obj, float):
        return obj if math.isfinite(obj) else None
    if isinstance(obj, dict):
        return {k: json_safe(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [json_safe(v) for v in obj]
    return obj
