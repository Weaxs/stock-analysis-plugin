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

_TOOL_DISPATCH: dict[str, dict] = json.loads((TOOLS_DIR / "tool_dispatch.json").read_text(encoding="utf-8"))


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


def _is_int_value(value) -> bool:
    return type(value) is int or (isinstance(value, float) and value.is_integer())


def _expand_tokens(tokens: list, args: dict, input_path: str | None, out: list) -> str | None:
    for token in tokens:
        if isinstance(token, str):
            out.append(token)
            continue
        if "pos" in token:
            key = token["pos"]
            raw = args.get(key)
            use_default = (not raw) if token.get("default_if_empty") else (raw is None)
            value = token["default"] if (use_default and "default" in token) else args[key]
            out.append(value)
            continue
        if "opt_pos" in token:
            value = args.get(token["opt_pos"])
            if value:
                out.append(value)
            continue
        if "switch" in token:
            if args.get(token["param"]):
                out.append(token["switch"])
            continue
        if "if_truthy" in token:
            branch = token["then"] if args.get(token["if_truthy"]) else token["else"]
            err = _expand_tokens(branch, args, input_path, out)
            if err:
                return err
            continue
        if "flag" in token:
            flag = token["flag"]
            if token.get("input_path"):
                out.extend([flag, input_path])
                continue
            if "b64_json" in token:
                encoded = base64.b64encode(
                    json.dumps(args[token["b64_json"]], ensure_ascii=False, separators=(",", ":")).encode("utf-8")
                ).decode("ascii")
                out.extend([flag, encoded])
                continue
            if "b64_str" in token:
                encoded = base64.b64encode(str(args[token["b64_str"]]).encode("utf-8")).decode("ascii")
                out.extend([flag, encoded])
                continue
            key = token["param"]
            when = token.get("when")
            if when == "truthy":
                if args.get(key):
                    out.extend([flag, args[key]])
                continue
            if when == "defined":
                if key in args and args[key] is not None:
                    out.extend([flag, args[key]])
                continue
            if when == "neq":
                if key in args and args[key] is not None and args[key] != token["neq"]:
                    out.extend([flag, args[key]])
                continue
            raw = args.get(key)
            value = token["default"] if (raw is None and "default" in token) else args[key]
            if token.get("int"):
                if not _is_int_value(value):
                    return f"{key} must be an integer"
                value = str(int(value))
            out.extend([flag, value])
    return None


def _dispatch_tool(name: str, args: dict) -> str:
    spec = _TOOL_DISPATCH[name]
    script = spec["script"]
    input_mode = spec.get("input")
    if input_mode is None:
        argv: list = []
        err = _expand_tokens(spec["args"], args, None, argv)
        if err:
            return json.dumps({"error": err})
        return _run(script, argv)
    payload = args if input_mode == "self" else args[input_mode]
    try:
        with tempfile.TemporaryDirectory(prefix="stock-analysis-") as directory:
            path = Path(directory) / "input.json"
            path.write_text(json.dumps(payload, ensure_ascii=False, allow_nan=False), encoding="utf-8")
            path.chmod(0o600)
            argv = []
            err = _expand_tokens(spec["args"], args, str(path), argv)
            if err:
                return json.dumps({"error": err})
            return _run(script, argv)
    except Exception:
        return json.dumps({"error": "Analysis input transport failed"})


def _make_handler(tool_name: str):
    def handler(args: dict, **kwargs) -> str:
        return _dispatch_tool(tool_name, args)

    handler.__name__ = tool_name
    handler.__qualname__ = tool_name
    return handler


for _tool_name in _TOOL_DISPATCH:
    globals()[_tool_name] = _make_handler(_tool_name)
