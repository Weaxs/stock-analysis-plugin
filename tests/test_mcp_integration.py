"""MCP stdio host: protocol round-trips over the real server process, plus in-process cancellation."""

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from hermes.schemas import TOOL_SCHEMAS

ROOT = Path(__file__).resolve().parents[1]
SERVER = ROOT / "mcp_host" / "server.py"
INIT = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}},
}
INITIALIZED = {"jsonrpc": "2.0", "method": "notifications/initialized"}


def _session(*messages, raw="", extra_args=()):
    # Keep stdin open until every request is answered: closing it is the MCP shutdown signal.
    body = raw + "".join(json.dumps(m, ensure_ascii=False) + "\n" for m in messages)
    expected = raw.count("\n") + sum("id" in m for m in messages)
    with subprocess.Popen(
        [sys.executable, str(SERVER), *extra_args],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
        encoding="utf-8",
    ) as proc:
        try:
            proc.stdin.write(body)
            proc.stdin.flush()
            responses = []
            while len(responses) < expected:
                line = proc.stdout.readline()
                if not line:
                    break
                msg = json.loads(line)
                if "id" in msg:
                    responses.append(msg)
            proc.stdin.close()
            assert proc.stdout.read() == ""
            assert proc.wait(30) == 0
        finally:
            proc.kill()
    assert all(r["jsonrpc"] == "2.0" for r in responses)
    return responses


def _by_id(*messages, extra_args=()):
    return {r["id"]: r for r in _session(*messages, extra_args=extra_args)}


def test_initialize_and_tools_list_match_hermes_schemas():
    got = _by_id(INIT, INITIALIZED, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    init = got[1]["result"]
    assert init["protocolVersion"] == "2025-06-18"
    assert init["capabilities"] == {
        "tools": {"listChanged": False},
        "prompts": {"listChanged": False},
        "resources": {"subscribe": False, "listChanged": False},
    }
    assert init["serverInfo"]["name"] == "stock-analysis"
    listed = got[2]["result"]["tools"]
    assert len(listed) == len(TOOL_SCHEMAS)
    by_name = {t["name"]: t for t in listed}
    for schema in TOOL_SCHEMAS:
        assert by_name[schema["name"]] == {
            "name": schema["name"],
            "description": schema["description"],
            "inputSchema": schema["parameters"],
        }


def test_prompts_and_resources_expose_bundled_skills():
    got = _by_id(
        INIT,
        INITIALIZED,
        {"jsonrpc": "2.0", "id": 2, "method": "prompts/list"},
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "prompts/get",
            "params": {"name": "stock-analysis", "arguments": {"request": "600519"}},
        },
        {"jsonrpc": "2.0", "id": 4, "method": "resources/list"},
        {
            "jsonrpc": "2.0",
            "id": 5,
            "method": "resources/read",
            "params": {"uri": "stock-skill://stock-analysis/SKILL.md"},
        },
        {"jsonrpc": "2.0", "id": 6, "method": "resources/read", "params": {"uri": "stock-skill://../../etc/passwd"}},
        {
            "jsonrpc": "2.0",
            "id": 7,
            "method": "resources/read",
            "params": {"uri": "stock-schema://report_schema.json"},
        },
    )
    prompts = got[2]["result"]["prompts"]
    assert len(prompts) == 27
    assert any(p["name"] == "intraday-support-t0" for p in prompts)
    assert any(p["name"] == "stock-analysis" for p in prompts)
    msg_text = got[3]["result"]["messages"][0]["content"]["text"]
    assert "[MCP 执行说明]" in msg_text
    assert "stock-schema://report_schema.json" in msg_text
    assert "用户请求：600519" in msg_text
    assert not msg_text.startswith("---")
    resources = got[4]["result"]["resources"]
    assert any(r["uri"] == "stock-skill://stock-analysis/SKILL.md" for r in resources)
    assert any(r["uri"] == "stock-schema://report_schema.json" for r in resources)
    assert "SKILL" in got[5]["result"]["contents"][0]["uri"]
    assert got[6]["error"]["code"] == -32602
    schema_content = got[7]["result"]["contents"][0]
    assert schema_content["mimeType"] == "application/json"
    assert isinstance(json.loads(schema_content["text"]), dict)


def test_discovery_and_core_profile_modes():
    with subprocess.Popen(
        [sys.executable, str(SERVER), "--discovery"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
        encoding="utf-8",
    ) as proc:
        try:

            def send(msg):
                proc.stdin.write(json.dumps(msg, ensure_ascii=False) + "\n")
                proc.stdin.flush()

            def read_until(target_id):
                notifications = []
                while True:
                    line = proc.stdout.readline()
                    assert line, f"EOF waiting for response id={target_id}"
                    msg = json.loads(line)
                    if msg.get("id") == target_id:
                        return msg, notifications
                    notifications.append(msg)

            send(INIT)
            init_resp, _ = read_until(1)
            assert init_resp["result"]["capabilities"]["tools"]["listChanged"] is True

            send(INITIALIZED)
            send({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
            list1, _ = read_until(2)
            assert [t["name"] for t in list1["result"]["tools"]] == ["stock_tool_search"]

            send(
                {
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "tools/call",
                    "params": {"name": "stock_tool_search", "arguments": {"query": "DCF 宏观", "limit": 5}},
                }
            )
            search_resp, notes = read_until(3)
            search_payload = json.loads(search_resp["result"]["content"][0]["text"])
            assert search_payload["matched"] >= 1
            assert any(n.get("method") == "notifications/tools/list_changed" for n in notes)

            # Request tools/list strictly after stock_tool_search has finished and replied.
            send({"jsonrpc": "2.0", "id": 4, "method": "tools/list"})
            list2, _ = read_until(4)
            expanded = [t["name"] for t in list2["result"]["tools"]]
            assert "stock_tool_search" in expanded and len(expanded) > 1

            proc.stdin.close()
            assert proc.stdout.read() == ""
            assert proc.wait(30) == 0
        finally:
            proc.kill()

    core = _by_id(
        INIT,
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "prompts/get",
            "params": {"name": "stock-analysis", "arguments": {"request": "600519"}},
        },
        extra_args=("--profile", "core"),
    )
    core_names = {t["name"] for t in core[2]["result"]["tools"]}
    assert len(core_names) == 19
    assert {"get_quote", "get_macro_anchors", "run_backtest", "render_stock_report"} <= core_names
    core_prompt = core[3]["result"]["messages"][0]["content"]["text"]
    core_preamble = core_prompt.split("\n\n", 1)[0]
    assert "--profile core" in core_preamble
    assert "render_stock_report" in core_preamble
    assert "stock_tool_search" not in core_preamble


def test_unsupported_protocol_version_gets_server_latest():
    init = dict(INIT, params=dict(INIT["params"], protocolVersion="1999-01-01"))
    assert _by_id(init)[1]["result"]["protocolVersion"] == "2025-11-25"


def test_tools_call_runs_python_cli():
    args = {
        "equity": 100000,
        "cash": 100000,
        "entry_price": 10,
        "stop_price": 9,
        "risk_fraction": 0.01,
        "lot_size": 100,
    }
    params = {"name": "calculate_position_size", "arguments": args}
    result = _by_id(INIT, INITIALIZED, {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": params})[3]
    assert result["result"]["isError"] is False
    payload = json.loads(result["result"]["content"][0]["text"])
    assert payload and "error" not in payload


def test_review_history_limit_uses_integer_value_not_json_number_spelling(tmp_path, monkeypatch):
    store = tmp_path / "reviews.jsonl"
    records = [{"review_date": f"2025-01-{day:02d}"} for day in range(1, 12)]
    store.write_text("".join(json.dumps(record) + "\n" for record in records), encoding="utf-8")
    monkeypatch.setenv("STOCK_REVIEW_STORE", str(store))

    got = _by_id(
        INIT,
        INITIALIZED,
        *(
            {
                "jsonrpc": "2.0",
                "id": request_id,
                "method": "tools/call",
                "params": {"name": "get_review_history", "arguments": args},
            }
            for request_id, args in enumerate(
                ({}, {"limit": 1}, {"limit": 1.0}, {"limit": 1.5}, {"limit": None}), start=2
            )
        ),
    )
    for request_id, expected in (
        (2, records[-10:][::-1]),
        (3, records[-1:]),
        (4, records[-1:]),
        (6, records[-10:][::-1]),
    ):
        result = got[request_id]["result"]
        assert result["isError"] is False, result
        assert json.loads(result["content"][0]["text"]) == {"count": len(expected), "records": expected}
    error = got[5]["result"]
    assert error["isError"] is True
    assert json.loads(error["content"][0]["text"]) == {"error": "limit must be an integer"}


def test_errors_are_json_rpc_errors_or_tool_error_results():
    got = _by_id(
        INIT,
        {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "no_such_tool", "arguments": {}}},
        {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "get_quote", "arguments": {}}},
        {"jsonrpc": "2.0", "id": 6, "method": "nope"},
        {"jsonrpc": "2.0", "id": 7, "method": "ping"},
        {"jsonrpc": "2.0", "method": "notifications/unknown"},
    )
    assert got[4]["error"]["code"] == -32602
    assert got[5]["result"]["isError"] is True
    assert "symbol" in json.loads(got[5]["result"]["content"][0]["text"])["error"]
    assert got[6]["error"]["code"] == -32601
    assert got[7]["result"] == {}
    assert len(got) == 5  # notifications get no response


def test_falsy_non_object_arguments_are_rejected():
    got = _by_id(
        {
            "jsonrpc": "2.0",
            "id": 8,
            "method": "tools/call",
            "params": {"name": "calculate_position_size", "arguments": 0},
        }
    )
    assert got[8]["error"]["code"] == -32602


def test_malformed_input_returns_parse_error_and_keeps_serving():

    responses = _session({"jsonrpc": "2.0", "id": 9, "method": "ping"}, raw="{not json\n[]\n")
    assert responses[0] == {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}
    assert responses[1]["id"] is None and responses[1]["error"]["code"] == -32600
    assert responses[2] == {"jsonrpc": "2.0", "id": 9, "result": {}}


@pytest.mark.parametrize("bad_id", [{"a": 1}, True])
def test_invalid_request_id_is_rejected_and_keeps_serving(bad_id):
    bad = {"jsonrpc": "2.0", "id": bad_id, "method": "tools/call", "params": {"name": "get_quote"}}
    responses = _session(bad, {"jsonrpc": "2.0", "id": 10, "method": "ping"})
    assert responses[0] == {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Request"}}
    assert responses[1] == {"jsonrpc": "2.0", "id": 10, "result": {}}


def test_mcp_leaves_hermes_runner_unchanged(tmp_path, monkeypatch):
    import hermes.tools as hermes_tools

    original = hermes_tools._run
    monkeypatch.syspath_prepend(str(ROOT / "mcp_host"))
    import server

    monkeypatch.setenv("STOCK_WATCHLIST_FILE", str(tmp_path / "missing.json"))
    result = server.call_tool({"name": "get_watchlist", "arguments": {}})
    assert result["isError"] is False
    assert hermes_tools._run is original
    assert hermes_tools._RUN_OVERRIDE.get() is None


def test_cancel_send_race_never_emits_late_response(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "mcp_host"))
    import server

    started = threading.Event()

    class SlowCancelCall(server._Call):
        def cancel(self):
            with self.lock:
                started.set()
                time.sleep(0.1)
                self.cancelled = True

    monkeypatch.setattr(server, "_Call", SlowCancelCall)
    monkeypatch.setattr(server, "call_tool", lambda params: started.wait(5) or {"content": []})

    in_r, in_w = os.pipe()
    out_r, out_w = os.pipe()
    stdin, stdout = os.fdopen(in_r, "rb"), os.fdopen(out_w, "wb")
    worker = threading.Thread(target=server.serve, args=(stdin, stdout), daemon=True)
    worker.start()
    feed, read = os.fdopen(in_w, "wb"), os.fdopen(out_r, "rb")

    def send(message):
        feed.write((json.dumps(message) + "\n").encode())
        feed.flush()

    send({"jsonrpc": "2.0", "id": 20, "method": "tools/call", "params": {"name": "x"}})
    send({"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": 20}})
    send({"jsonrpc": "2.0", "id": 21, "method": "ping"})
    first = json.loads(read.readline())
    feed.close()
    worker.join(10)
    stdout.close()
    remaining = read.read()
    read.close()
    stdin.close()
    assert not worker.is_alive()
    assert first["id"] == 21
    assert remaining == b""


def test_cancel_kills_nested_cli_process_tree(tmp_path, monkeypatch):
    import hermes.tools as hermes_tools

    monkeypatch.syspath_prepend(str(ROOT / "mcp_host"))
    import server

    pid_file = tmp_path / "nested-pids"
    (tmp_path / "stock_data.py").write_text(
        "import os, subprocess, sys, time\n"
        "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
        f"open({str(pid_file)!r}, 'w').write(f'{{os.getpid()}} {{child.pid}}')\n"
        "time.sleep(60)\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(hermes_tools, "TOOLS_DIR", tmp_path)

    in_r, in_w = os.pipe()
    out_r, out_w = os.pipe()
    stdin, stdout = os.fdopen(in_r, "rb"), os.fdopen(out_w, "wb")
    worker = threading.Thread(target=server.serve, args=(stdin, stdout), daemon=True)
    worker.start()
    feed, read = os.fdopen(in_w, "wb"), os.fdopen(out_r, "rb")
    pids = []

    def send(message):
        feed.write((json.dumps(message) + "\n").encode())
        feed.flush()

    try:
        call = {"name": "get_quote", "arguments": {"symbol": "X"}}
        send({"jsonrpc": "2.0", "id": 30, "method": "tools/call", "params": call})
        deadline = time.time() + 30
        while not pid_file.exists() and time.time() < deadline:
            time.sleep(0.05)
        pids = [int(value) for value in pid_file.read_text().split()]
        send({"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": 30}})
        send({"jsonrpc": "2.0", "id": 31, "method": "ping"})
        assert json.loads(read.readline())["id"] == 31
        deadline = time.time() + 10
        while any(_alive(pid) for pid in pids) and time.time() < deadline:
            time.sleep(0.05)
        assert all(not _alive(pid) for pid in pids)
        feed.close()
        worker.join(10)
        assert not worker.is_alive()
    finally:
        for pid in pids:
            try:
                if sys.platform == "win32":
                    subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)], capture_output=True)
                else:
                    os.kill(pid, 9)
            except (ProcessLookupError, PermissionError):
                pass
        feed.close()
        stdout.close()
        worker.join(10)
        read.close()
        stdin.close()


def _alive(pid):

    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        kernel32.GetExitCodeProcess.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        try:
            status = wintypes.DWORD()
            return bool(kernel32.GetExitCodeProcess(handle, ctypes.byref(status))) and status.value == 259
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def test_cancelled_notification_kills_child_and_suppresses_response(tmp_path, monkeypatch):
    import hermes.tools as hermes_tools

    monkeypatch.syspath_prepend(str(ROOT / "mcp_host"))
    import server

    pid_file = tmp_path / "pid"
    (tmp_path / "stock_data.py").write_text(
        f"import os, time\nopen({str(pid_file)!r}, 'w').write(str(os.getpid()))\ntime.sleep(60)\n", encoding="utf-8"
    )
    monkeypatch.setattr(hermes_tools, "TOOLS_DIR", tmp_path)

    in_r, in_w = os.pipe()
    out_r, out_w = os.pipe()
    stdin, stdout = os.fdopen(in_r, "rb"), os.fdopen(out_w, "wb")
    worker = threading.Thread(target=server.serve, args=(stdin, stdout), daemon=True)
    worker.start()
    feed, read = os.fdopen(in_w, "wb"), os.fdopen(out_r, "rb")

    def send(message):
        feed.write((json.dumps(message) + "\n").encode())
        feed.flush()

    call = {"name": "get_quote", "arguments": {"symbol": "X"}}
    send({"jsonrpc": "2.0", "id": 10, "method": "tools/call", "params": call})
    deadline = time.time() + 30
    while not (pid_file.exists() and pid_file.read_text()) and time.time() < deadline:
        time.sleep(0.05)
    pid = int(pid_file.read_text())
    send({"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": 10}})
    send({"jsonrpc": "2.0", "id": 11, "method": "ping"})
    assert json.loads(read.readline()) == {"jsonrpc": "2.0", "id": 11, "result": {}}
    deadline = time.time() + 10
    while _alive(pid) and time.time() < deadline:
        time.sleep(0.05)
    assert not _alive(pid)
    feed.close()
    worker.join(10)
    assert not worker.is_alive()
    stdout.close()
    remaining = read.read()
    read.close()
    stdin.close()
    assert remaining == b""  # no late response for the cancelled id


def test_parallel_calls_share_bounded_python_slots(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "mcp_host"))
    import server

    lock = threading.Lock()
    running, peak = 0, 0

    def slot(call, script, argv):
        nonlocal running, peak
        with lock:
            running += 1
            peak = max(peak, running)
        time.sleep(0.05)
        with lock:
            running -= 1
        return "{}"

    monkeypatch.setattr(server, "_run_slot", slot)
    workers = [threading.Thread(target=server._run, args=("stock_data.py", ["quote", "X"])) for _ in range(12)]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(10)
    assert peak == 4


def test_intraday_t0_mcp_dispatch_respects_mode_and_data_gaps():
    def call(id_, arguments):
        return {
            "jsonrpc": "2.0",
            "id": id_,
            "method": "tools/call",
            "params": {"name": "analyze_intraday_t0", "arguments": arguments},
        }

    with_limits = {
        "bars": [
            {"timestamp": "2026-11-30T09:31:00+08:00", "open": 10, "high": 10, "low": 10, "close": 10, "volume": 100}
        ],
        "support": {"price": 10, "basis": "platform", "as_of": "2026-11-30T09:30:00+08:00"},
        "price_limits": {"lower": 9, "upper": 11},
    }
    without_limits = {key: value for key, value in with_limits.items() if key != "price_limits"}
    got = _by_id(
        INIT,
        INITIALIZED,
        call(101, {"bars": []}),
        call(102, {"mode": "backtest", "sessions": []}),
    )
    got.update(_by_id(INIT, INITIALIZED, call(103, with_limits), call(104, without_limits)))
    observation = got[101]["result"]
    backtest = got[102]["result"]
    assert observation["isError"] is False
    assert json.loads(observation["content"][0]["text"])["support_level"] == "unavailable"
    assert backtest["isError"] is True
    assert "backtest requires order" in json.loads(backtest["content"][0]["text"])["error"]
    priced = got[103]["result"]
    assert priced["isError"] is False
    payload = json.loads(priced["content"][0]["text"])
    assert payload["price_limits"] == {"lower": 9, "upper": 11}
    assert "price_limits_missing" not in payload["no_trade_conditions"]
    unpriced = got[104]["result"]
    assert unpriced["isError"] is False
    payload = json.loads(unpriced["content"][0]["text"])
    assert payload["price_limits"] is None
    assert "price_limits_missing" in payload["no_trade_conditions"]


def _intraday_request(request_id, **arguments):
    return {
        "jsonrpc": "2.0",
        "id": request_id,
        "method": "tools/call",
        "params": {"name": "analyze_intraday_t0", "arguments": arguments},
    }


def test_mcp_rejects_oversized_intraday_call_and_keeps_connection_open():
    got = _by_id(
        INIT,
        _intraday_request(101, bars=[], tick_side_basis="x" * (8 * 1024 * 1024)),
        {"jsonrpc": "2.0", "id": 102, "method": "ping"},
    )
    assert got[101]["error"]["code"] == -32000
    assert "8 MiB" in got[101]["error"]["message"]
    assert got[102]["result"] == {}


def test_mcp_limits_pending_intraday_calls_before_worker_dispatch(monkeypatch):
    from io import BytesIO

    from mcp_host import server

    entered = []
    release = threading.Event()

    def hold_call(params):
        entered.append(params["arguments"]["probe"])
        release.wait(5)
        return {"content": []}

    monkeypatch.setattr(server, "call_tool", hold_call)

    class Input:
        def __iter__(self):
            for request_id in range(1, 4):
                yield (json.dumps(_intraday_request(request_id, probe=request_id)) + "\n").encode()
            release.set()
            yield b'{"jsonrpc":"2.0","id":4,"method":"ping"}\n'

    stdout = BytesIO()
    server.serve(Input(), stdout)
    got = {message["id"]: message for message in map(json.loads, stdout.getvalue().splitlines())}
    assert got[3]["error"]["code"] == -32000
    assert "busy" in got[3]["error"]["message"]
    assert got[4]["result"] == {}
    assert sorted(entered) == [1, 2]


def test_completed_intraday_call_frees_slot_before_response(monkeypatch):
    from io import BytesIO
    from queue import Queue

    from mcp_host import server

    input_lines = Queue()
    output_lines = Queue()
    finish_second = threading.Event()
    tried_replacement = threading.Event()
    semaphore = threading.BoundedSemaphore(2)
    attempts = 0

    class TracedAdmission:
        def acquire(self, *, blocking):
            nonlocal attempts
            admitted = semaphore.acquire(blocking=blocking)
            attempts += 1
            if attempts == 3:
                tried_replacement.set()
            return admitted

        def release(self):
            semaphore.release()

    def hold_call(params):
        probe = params["arguments"]["probe"]
        if probe == 2:
            assert finish_second.wait(5)
        return {"content": []}

    def submit(request_id):
        input_lines.put((json.dumps(_intraday_request(request_id, probe=request_id)) + "\n").encode())

    class Output(BytesIO):
        def write(self, data):
            message = json.loads(data)
            output_lines.put(message)
            if message["id"] == 1:
                submit(3)
                assert tried_replacement.wait(5)
            return super().write(data)

    monkeypatch.setattr(server.threading, "BoundedSemaphore", lambda _: TracedAdmission())
    monkeypatch.setattr(server, "call_tool", hold_call)
    submit(1)
    submit(2)
    t = threading.Thread(target=server.serve, args=(iter(input_lines.get, None), Output()), daemon=True)
    t.start()
    try:
        results = {line["id"]: line for line in (output_lines.get(timeout=5), output_lines.get(timeout=5))}
        assert results[3]["result"] == {"content": []}
    finally:
        finish_second.set()
        input_lines.put(None)
        t.join(5)
    assert not t.is_alive()


def test_mcp_worker_pool_reuses_warm_worker_across_calls():
    from mcp_host import server

    call1 = {
        "jsonrpc": "2.0",
        "id": 10,
        "method": "tools/call",
        "params": {"name": "get_market_capabilities", "arguments": {"market": "A"}},
    }
    call2 = {
        "jsonrpc": "2.0",
        "id": 11,
        "method": "tools/call",
        "params": {"name": "get_market_capabilities", "arguments": {"market": "US"}},
    }
    call3 = {
        "jsonrpc": "2.0",
        "id": 12,
        "method": "tools/call",
        "params": {"name": "parse_stock_list", "arguments": {"text": ""}},
    }
    call4 = {
        "jsonrpc": "2.0",
        "id": 13,
        "method": "tools/call",
        "params": {"name": "get_market_capabilities", "arguments": {"market": ""}},
    }
    got = _by_id(INIT, INITIALIZED, call1, call2, call3, call4)
    assert got[10]["result"]["isError"] is False
    assert got[11]["result"]["isError"] is False
    assert got[12]["result"]["isError"] is False
    assert got[13]["result"]["isError"] is False
    assert json.loads(got[10]["result"]["content"][0]["text"])["market"] == "A"
    assert json.loads(got[11]["result"]["content"][0]["text"])["market"] == "US"
    assert json.loads(got[12]["result"]["content"][0]["text"])["items"] == []
    assert json.loads(got[13]["result"]["content"][0]["text"])["market"] == "A"
    # Verify in-process pool reuse directly
    pool = server._WorkerPool(max_idle=2)
    try:
        from hermes import tools as hermes_tools

        py = hermes_tools._find_python()
        p1 = pool.acquire(py, hermes_tools.TOOLS_DIR)
        pid1 = p1.pid
        pool.release(p1, py, hermes_tools.TOOLS_DIR)
        p2 = pool.acquire(py, hermes_tools.TOOLS_DIR)
        assert p2.pid == pid1
        pool.release(p2, py, hermes_tools.TOOLS_DIR)
    finally:
        pool.shutdown()


def test_mcp_worker_pool_cancel_timeout_and_crash_recovery(tmp_path, monkeypatch):
    import shutil

    import hermes.tools as hermes_tools
    from mcp_host import server

    shutil.copy2(ROOT / "tools" / "_worker.py", tmp_path / "_worker.py")
    shutil.copy2(ROOT / "tools" / "_subproc.py", tmp_path / "_subproc.py")
    (tmp_path / "cli_budgets.json").write_text("{}", encoding="utf-8")
    pid_file = tmp_path / "worker-pids"
    (tmp_path / "stock_data.py").write_text(
        "import json, os, subprocess, sys, time\n"
        "def main():\n"
        "    sym = sys.argv[2]\n"
        "    if sym == 'SLEEP':\n"
        "        child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
        f"        open({str(pid_file)!r}, 'w').write(f'{{os.getpid()}} {{child.pid}}')\n"
        "        time.sleep(60)\n"
        "    if sym == 'CRASH':\n"
        "        os._exit(2)\n"
        "    if sym == 'RET1':\n"
        "        print(json.dumps({'symbol': sym}))\n"
        "        return 1\n"
        "    print(json.dumps({'symbol': sym, 'pid': os.getpid()}))\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(hermes_tools, "TOOLS_DIR", tmp_path)
    pool = server._WorkerPool(max_idle=2)
    monkeypatch.setattr(server, "_WORKER_POOL", pool)
    try:
        # 1. Timeout disposes worker and next call recovers on a fresh worker
        monkeypatch.setattr(hermes_tools, "command_timeout", lambda *_: -29.8)
        timed_out = json.loads(server._run_slot(server._Call(), "stock_data.py", ["quote", "SLEEP"]))
        assert timed_out == {"error": "Python command timed out"}
        assert len(pool._idle) == 0

        # 2. Crash (unexpected EOF) disposes cleanly and next call succeeds
        monkeypatch.setattr(hermes_tools, "command_timeout", lambda *_: 10)
        crashed = json.loads(server._run_slot(server._Call(), "stock_data.py", ["quote", "CRASH"]))
        assert "error" in crashed
        assert len(pool._idle) == 0
        ok = json.loads(server._run_slot(server._Call(), "stock_data.py", ["quote", "OK"]))
        assert ok["symbol"] == "OK"
        assert len(pool._idle) == 1
        ret1 = json.loads(server._run_slot(server._Call(), "stock_data.py", ["quote", "RET1"]))
        assert "exit 1" in ret1["error"]

        # 3. Cancel kills pooled worker + nested child and does not return it to idle
        pid_file.unlink(missing_ok=True)
        call = server._Call()
        result_box = []
        t = threading.Thread(
            target=lambda: result_box.append(server._run_slot(call, "stock_data.py", ["quote", "SLEEP"])),
            daemon=True,
        )
        t.start()
        pids: list[int] = []
        deadline = time.time() + 10
        while time.time() < deadline:
            if pid_file.exists():
                parts = pid_file.read_text().split()
                if len(parts) == 2 and all(p.isdigit() for p in parts):
                    pids = [int(v) for v in parts]
                    break
            time.sleep(0.05)
        assert len(pids) == 2
        call.cancel()
        t.join(10)
        assert not t.is_alive()
        assert json.loads(result_box[0]) == {"error": "Cancelled"}
        assert len(pool._idle) == 0
        deadline = time.time() + 5
        while any(_alive(pid) for pid in pids) and time.time() < deadline:
            time.sleep(0.05)
        assert all(not _alive(pid) for pid in pids)
    finally:
        pool.shutdown()


def test_worker_execute_edge_cases_and_module_cleanup(tmp_path, monkeypatch):
    import tools._worker as worker

    monkeypatch.setattr(worker, "TOOLS_DIR", tmp_path)
    monkeypatch.setattr(worker, "_MODULES", {})

    # Unknown / traversal script rejected
    assert worker._execute("../outside.py", [])["returncode"] == 1

    # Script without main() fails cleanly
    (tmp_path / "no_main.py").write_text("X = 1\n", encoding="utf-8")
    assert worker._execute("no_main.py", [])["returncode"] == 1

    # SystemExit variants: None -> 0, int -> int, str -> 1
    (tmp_path / "exits.py").write_text(
        "import sys\n"
        "def main():\n"
        "    mode = sys.argv[1]\n"
        "    if mode == 'none': raise SystemExit(None)\n"
        "    if mode == 'two': raise SystemExit(2)\n"
        "    raise SystemExit('boom')\n",
        encoding="utf-8",
    )
    assert worker._execute("exits.py", ["none"])["returncode"] == 0
    assert worker._execute("exits.py", ["two"])["returncode"] == 2
    assert worker._execute("exits.py", ["str"])["returncode"] == 1

    # Failed exec_module does not poison sys.modules and surfaces scrubbed error type
    (tmp_path / "broken_mod.py").write_text("raise RuntimeError('init failed')\n", encoding="utf-8")
    broken = worker._execute("broken_mod.py", [])
    assert broken["returncode"] == 1
    assert json.loads(broken["stdout"]) == {"error": "Python command failed (RuntimeError)"}
    assert "broken_mod" not in sys.modules
    # Fixing the script lets a subsequent load succeed
    (tmp_path / "broken_mod.py").write_text("def main(): print('ok')\n", encoding="utf-8")
    res = worker._execute("broken_mod.py", [])
    assert res["returncode"] == 0
    assert res["stdout"].strip() == "ok"
    assert res["retire"] is False
    sys.modules.pop("broken_mod", None)

    # request_retire() flags retire=True only for that invocation
    (tmp_path / "retire_mod.py").write_text(
        "import sys\n"
        "def main():\n"
        "    w = sys.modules.get('tools._worker') or sys.modules.get('_worker')\n"
        "    w.request_retire()\n"
        "    print('{\"ok\": true}')\n",
        encoding="utf-8",
    )
    retired = worker._execute("retire_mod.py", [])
    assert retired["returncode"] == 0
    assert retired["retire"] is True
    sys.modules.pop("retire_mod", None)


def test_kline_count_round_trip(offline_kline_symbol):
    rows = list(range(1, 61))
    got = _by_id(
        INIT,
        INITIALIZED,
        *(
            {
                "jsonrpc": "2.0",
                "id": index,
                "method": "tools/call",
                "params": {"name": "get_kline", "arguments": {"symbol": offline_kline_symbol, **args}},
            }
            for index, args in enumerate(({}, {"count": 1.0}, {"count": 1.5}, {"count": 0}, {"count": -1}), 2)
        ),
    )
    for index, expected in ((2, rows), (3, rows[-1:])):
        result = got[index]["result"]
        assert not result["isError"]
        assert [row["close"] for row in json.loads(result["content"][0]["text"])] == expected
    for index in (4, 5, 6):
        result = got[index]["result"]
        assert result["isError"]
        assert "count" in json.loads(result["content"][0]["text"])["error"]


@pytest.mark.parametrize(
    "name,tool,fields",
    [
        ("watchlist-digest", "compare_analysis_snapshots", ["last_good", "as_of", "blocked"]),
        ("thesis-review", "get_financials", ["next_check_date", "latest_quarter", "period"]),
        ("event-agenda", "get_earnings_calendar", ["old_date", "new_date", "changes", "published_at"]),
        ("paper-trading", "get_kline", ["signal_date", "execution_date", "cash_delta", "quantity_delta"]),
    ],
)
def test_host_workflow_prompt(name, tool, fields):
    reply = _by_id(
        INIT,
        INITIALIZED,
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "prompts/get",
            "params": {"name": name, "arguments": {"request": "run_id=sample"}},
        },
    )
    body = reply[2]["result"]["messages"][0]["content"]["text"]
    assert tool in body and "run_id=sample" in body and "next_state" in body
    assert all(field in body for field in fields)


def test_research_calls_via_stdio(stateless_fixtures):

    prices = [{"date": f"2026-01-{i:02d}", "close": 10} for i in range(1, 12)]

    def request(i, name, **extra):
        return {
            "jsonrpc": "2.0",
            "id": i,
            "method": "tools/call",
            "params": {"name": name, "arguments": {**stateless_fixtures[name]["args"], **extra}},
        }

    got = _by_id(
        INIT,
        INITIALIZED,
        request(2, "estimate_strategy_capacity"),
        request(3, "estimate_strategy_capacity", days=2),
        request(4, "attribute_portfolio_return", cost_return=0.01, actual_return=0.12),
        request(5, "analyze_portfolio_lookthrough"),
        request(6, "analyze_earnings_revisions"),
        request(7, "evaluate_factor"),
        request(8, "find_similar_periods", prices=prices, top=1),
        request(9, "find_similar_periods", prices=prices),
        request(10, "attribute_portfolio_return"),
    )

    def result(i):
        return json.loads(got[i]["result"]["content"][0]["text"])

    assert result(2)["max_capital"] == 5000
    assert result(3)["max_capital"] == 10000
    assert result(4)["residual"] == pytest.approx(0.03)
    assert result(5)["undisclosed_weight"] == pytest.approx(0.8)
    assert result(6)["eps_change"] == 1
    assert result(7)["mean_rank_ic"] == pytest.approx(1)
    assert len(result(8)["matches"]) == 1
    assert len(result(9)["matches"]) == 2
    assert result(10)["costs"] == 0 and result(10)["residual"] is None
