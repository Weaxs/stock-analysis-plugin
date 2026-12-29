#!/usr/bin/env python3
"""Explicit-input research calculations. No account, watchlist or history storage."""

import json
import sys
from pathlib import Path

_TOOLS_DIR = str(Path(__file__).resolve().parent)
if _TOOLS_DIR not in sys.path:
    sys.path.insert(0, _TOOLS_DIR)

from _research_attribution import attribution, lookthrough, revisions  # noqa: E402
from _research_disclosures import disclosure, snapshot  # noqa: E402
from _research_events import event_study, robustness  # noqa: E402
from _research_inputs import RawNumber, json_dumps_exact, number  # noqa: E402
from _research_portfolio import comparison, portfolio, position_size, rebalance  # noqa: E402
from _research_signals import UnsupportedSecMetric, capacity, factor, similarity  # noqa: E402
from _research_valuation import dcf, peers  # noqa: E402
from _subproc import JsonArgumentParser, json_safe, utf8_stdio  # noqa: E402


def desktop(p):
    from _desktop_research import desktop as analyze

    return analyze(p)


RESEARCH_COMMANDS = {
    "desktop": desktop,
    "comparison": comparison,
    "factor": factor,
    "similarity": similarity,
    "capacity": capacity,
    "revisions": revisions,
    "lookthrough": lookthrough,
    "attribution": attribution,
}

COMMANDS = {
    **RESEARCH_COMMANDS,
    "position_size": position_size,
    "dcf": dcf,
    "portfolio": portfolio,
    "rebalance": rebalance,
    "peers": peers,
    "disclosure": disclosure,
    "snapshot": snapshot,
    "event_study": event_study,
    "robustness": robustness,
}


def main():
    utf8_stdio()
    parser = JsonArgumentParser(description=__doc__)
    parser.add_argument("command", choices=COMMANDS)
    parser.add_argument("--input", help="JSON file; otherwise read stdin")
    args = parser.parse_args()
    try:
        raw = Path(args.input).read_text(encoding="utf-8") if args.input else sys.stdin.read()

        def reject_constant(_value):
            raise ValueError("JSON numbers must be finite")

        payload = json.loads(
            raw,
            parse_constant=reject_constant,
            parse_float=RawNumber
            if args.command in {"rebalance", "portfolio"}
            else lambda value: number(float(value), "JSON number"),
            parse_int=RawNumber if args.command in {"rebalance", "portfolio"} else None,
        )
        if not isinstance(payload, dict):
            raise ValueError("input must be a JSON object")
        result = COMMANDS[args.command](payload)
        if args.command in RESEARCH_COMMANDS or args.command == "robustness":
            result = json_safe(result)
        output = (
            json_dumps_exact(result)
            if args.command in {"rebalance", "portfolio"}
            else json.dumps(result, ensure_ascii=False, allow_nan=False)
        )
        output.encode("utf-8")
    except UnsupportedSecMetric as exc:
        result = {"error": str(exc)}
        output = json.dumps(result)
    except (ValueError, TypeError, KeyError, IndexError, OverflowError, OSError):
        result = {
            "error": "Invalid input: check required fields, types, finite values, dates and documented constraints"
        }
        output = json.dumps(result)
    except Exception:
        result = {"error": "Analysis failed; check input and installed dependencies"}
        output = json.dumps(result)
    print(output)
    return 1 if "error" in result else 0


if __name__ == "__main__":
    sys.exit(main())
