#!/usr/bin/env python3
"""Persistent stdio NDJSON worker for MCP host to amortize Python and library startup."""

import contextlib
import importlib.util
import io
import json
import os
import sys
from pathlib import Path

TOOLS_DIR = Path(__file__).resolve().parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from _subproc import utf8_stdio  # noqa: E402

_MODULES: dict[str, object] = {}


def _load_script(script: str):
    module = _MODULES.get(script)
    if module is not None:
        return module
    path = (TOOLS_DIR / script).resolve()
    if path.parent != TOOLS_DIR or not path.is_file():
        raise FileNotFoundError(f"Unknown tool script: {script}")
    mod_name = path.stem
    if mod_name in sys.modules:
        module = sys.modules[mod_name]
    else:
        spec = importlib.util.spec_from_file_location(mod_name, path)
        if spec is None or spec.loader is None:
            raise ImportError(f"Cannot load {script}")
        module = importlib.util.module_from_spec(spec)
        sys.modules[mod_name] = module
        try:
            spec.loader.exec_module(module)
        except BaseException:
            sys.modules.pop(mod_name, None)
            raise
    _MODULES[script] = module
    return module


def _execute(script: str, argv: list[str]) -> dict:
    buf = io.StringIO()
    old_argv = sys.argv
    old_stdin = sys.stdin
    returncode = 0
    try:
        module = _load_script(script)
        main_fn = getattr(module, "main", None)
        if main_fn is None:
            raise AttributeError(f"{script} has no main()")
        sys.argv = [str(TOOLS_DIR / script), *argv]
        sys.stdin = io.StringIO("")
        with contextlib.redirect_stdout(buf):
            ret = main_fn()
        if isinstance(ret, int) and not isinstance(ret, bool):
            returncode = ret
    except SystemExit as exc:
        code = exc.code
        if code is None:
            returncode = 0
        elif isinstance(code, int):
            returncode = code
        else:
            returncode = 1
    except Exception:
        returncode = 1
    finally:
        sys.argv = old_argv
        sys.stdin = old_stdin
    inproc = sys.modules.get("_inproc") or sys.modules.get("tools._inproc")
    retire = bool(inproc and getattr(inproc, "is_poisoned", lambda: False)())
    return {"returncode": returncode, "stdout": buf.getvalue(), "retire": retire}


def main() -> None:
    utf8_stdio()
    # Isolate protocol pipes from FD 0 and FD 1 so tool stdin fallbacks cannot hang
    # and stray native/grandchild stdout writes cannot corrupt NDJSON framing.
    proto_in_fd = os.dup(0)
    proto_out_fd = os.dup(1)
    devnull_fd = os.open(os.devnull, os.O_RDONLY)
    try:
        os.dup2(devnull_fd, 0)
    finally:
        os.close(devnull_fd)
    os.dup2(2, 1)
    with (
        os.fdopen(proto_in_fd, "r", encoding="utf-8") as proto_in,
        os.fdopen(proto_out_fd, "w", encoding="utf-8") as proto_out,
    ):
        for raw in proto_in:
            raw = raw.strip()
            if not raw:
                continue
            try:
                req = json.loads(raw)
                result = _execute(str(req["script"]), [str(a) for a in req.get("argv", [])])
            except Exception:
                result = {"returncode": 1, "stdout": ""}
            proto_out.write(json.dumps(result, ensure_ascii=False) + "\n")
            proto_out.flush()


if __name__ == "__main__":
    main()
