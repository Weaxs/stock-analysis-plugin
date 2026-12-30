"""Check the shared dispatch against real CLI parsers without executing any analysis."""

import argparse
import runpy
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

from hermes.schemas import TOOL_SCHEMAS
from hermes.tools import _TOOL_DISPATCH, _expand_tokens

ROOT = Path(__file__).resolve().parents[1]
SYNC = runpy.run_path(str(ROOT / "scripts/sync-tool-catalog.py"))


@pytest.mark.parametrize(
    "spec, message",
    [
        ({"args": ["quote"]}, "not forwarded"),
        ({"args": ["quote", {"pos": "typo"}]}, "unknown"),
        ({"args": ["quote", {"if_truthy": "symbol", "then": [], "else": []}]}, "not forwarded"),
        ({"args": ["quote"], "input": "self"}, "input_path"),
        ({"args": ["quote", {"flag": "--input", "input_path": True}]}, "input_path"),
        ({"args": ["quote", {"param": "symbol"}]}, "not forwarded"),
        ({"args": ["quote", {"pos": "symbol", "default": "typo"}]}, "default"),
    ],
)
def test_catalog_rejects_drift(spec, message):
    schema = {"name": "get_quote", "parameters": {"properties": {"symbol": {"type": "string", "enum": ["AAPL"]}}}}
    with pytest.raises(ValueError, match=message):
        SYNC["validate_dispatch"](schema, spec)


def test_catalog_rejects_routing_a_tool_to_another_valid_command():
    spec = _TOOL_DISPATCH["get_quote"]
    wrong = {**spec, "args": ["fund_quote", *spec["args"][1:]]}
    with pytest.raises(ValueError, match="same CLI command"):
        SYNC["validate_catalog"](TOOL_SCHEMAS, {**_TOOL_DISPATCH, "get_quote": wrong})


class ParserReady(BaseException):
    """Escape even CLIs that translate application exceptions into error JSON."""


def _capture(parser, *args, **kwargs):
    raise ParserReady(parser)


def _cli_parser(script):
    with (
        patch.object(sys, "path", sys.path.copy()),
        patch.object(argparse.ArgumentParser, "parse_args", _capture),
        pytest.raises(ParserReady) as ready,
    ):
        runpy.run_path(str(ROOT / "tools" / script))["main"]()
    return ready.value.args[0]


def _parse(parser, tokens, args):
    argv = []
    assert _expand_tokens(tokens, args, "input.json", argv) is None
    return parser.parse_args(list(map(str, argv)))


def test_dragon_tiger_does_not_turn_an_empty_filter_into_an_unfiltered_query():
    spec = _TOOL_DISPATCH["get_dragon_tiger"]
    parser = _cli_parser(spec["script"])
    assert _parse(parser, spec["args"], {}).symbol is None
    assert _parse(parser, spec["args"], {"symbol": ""}).symbol == ""


def test_capabilities_dispatch_prefers_a_symbol_over_an_explicit_market():
    spec = _TOOL_DISPATCH["get_market_capabilities"]
    parser = _cli_parser(spec["script"])
    assert _parse(parser, spec["args"], {"symbol": "^HSI"}).symbol == "^HSI"
    assert _parse(parser, spec["args"], {"market": "HK"}).market == "HK"
    assert _parse(parser, spec["args"], {"symbol": "^HSI", "market": "US"}).symbol == "^HSI"


def test_shared_dispatch_matches_real_commands_and_defaults():
    # These choices are mandatory in the CLI, so only the host can supply their defaults.
    host_defaults = {
        "get_market_capabilities": {"market": "A"},
        "get_trading_days": {"command": "next"},
        "analyze_intraday_t0": {"command": "analyze"},
    }
    parsers = {}
    for schema in TOOL_SCHEMAS:
        name, params = schema["name"], schema["parameters"]
        spec = _TOOL_DISPATCH[name]
        script, tokens = spec["script"], spec["args"]
        if script not in parsers:
            parsers[script] = _cli_parser(script)
        parser = parsers[script]
        if script in ("stock_data.py", "value_data.py"):
            assert tokens[0] == name.removeprefix("get_"), name
        # Compare argparse's actual converted defaults to an omitted-parameter host call.
        sample = {
            key: prop["enum"][0]
            if "enum" in prop
            else {"boolean": True, "number": i, "integer": i}.get(prop.get("type"), key)
            for i, (key, prop) in enumerate(params["properties"].items(), 2)
        }
        required = {k: sample[k] for k in params.get("required", [])}
        cli_defaults = [tokens[0]]
        for token in tokens[1:]:
            if isinstance(token, dict) and token.get("when") == "neq":
                # A value omitted by the host must match the CLI's own default.
                cli_defaults.extend([token["flag"], str(token["neq"])])
            elif not isinstance(token, dict) or "default" not in token:
                cli_defaults.append(token)
        parsed = _parse(parser, tokens, required)
        assert parsed == _parse(parser, cli_defaults, required), name
        assert host_defaults.get(name, {}).items() <= vars(parsed).items(), name
        if "input" in spec:
            assert str(parsed.input) == "input.json", name
        # A valid flag can still deliver the value to the wrong option (e.g. target vs stop price).
        explicit = vars(_parse(parser, tokens, sample))
        for token in tokens[1:]:
            if not isinstance(token, dict):
                continue
            key = token.get("param") or token.get("pos") or token.get("opt_pos")
            if key:
                dest = {"forward_days": "forward", "kline_period": "period"}.get(key, key)
                assert explicit[dest] in (sample[key], str(sample[key])), (name, key)
        if isinstance(tokens[0], dict):
            key = tokens[0]["pos"]
            for command in params["properties"][key]["enum"]:
                assert _parse(parser, tokens, {**sample, key: command}).command == command, name
