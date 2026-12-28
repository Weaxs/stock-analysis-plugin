"""Fixed CLI responses installed only in a disposable host package."""

import argparse
import json
from pathlib import Path


def install_fixture(tools, case, log):
    source = Path(__file__).read_text(encoding="utf-8")
    for script, name in (("stock_data.py", "get_quote"), ("backtest.py", "run_backtest")):
        payload = case["tools"][name]
        (tools / script).write_text(
            f"{source}\ndef main():\n    serve({name!r}, {payload!r}, {str(log)!r})\n\n"
            f'if __name__ == "__main__":\n    main()\n',
            encoding="utf-8",
        )


def serve(name, payload, log):
    parser = argparse.ArgumentParser()
    if name == "run_backtest":
        parser.add_argument("command", choices=["run"])
        parser.add_argument("strategy", choices=["fixture.yaml"])
        parser.add_argument("--start")
        parser.add_argument("--end")
        parser.add_argument("--capital", type=float)
    else:
        parser.add_argument("command", choices=["quote"])
    parser.add_argument("symbol", choices=[payload["symbol"]])
    args = vars(parser.parse_args())
    del args["command"]
    with open(log, "a", encoding="utf-8") as stream:
        stream.write(json.dumps({"name": name, "args": args, "result": payload}) + "\n")
    print(json.dumps(payload))
