"""Validate the shared tool contracts and derive host manifests and documentation counts."""

import argparse
import json
import re
import runpy
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _tokens(args):
    for token in args:
        if isinstance(token, dict):
            yield token
            if "if_truthy" in token:
                yield from _tokens(token["then"])
                yield from _tokens(token["else"])


def validate_dispatch(schema, spec):
    name = schema["name"]
    props = schema["parameters"].get("properties", {})
    tokens = list(_tokens(spec["args"]))
    mode = spec.get("input")
    paths = [t.get("flag") for t in tokens if t.get("input_path")]
    if paths != (["--input"] if mode is not None else []):
        raise ValueError(f"{name}: input and input_path must be paired")
    forwarded = set(props) if mode == "self" else set()
    if mode and mode != "self":
        forwarded.add(mode)
    # Reading a condition does not itself send the parameter to the CLI.
    guards = {t["if_truthy"] for t in tokens if "if_truthy" in t}
    for token in tokens:
        if "pos" in token or "opt_pos" in token:
            key = token.get("pos") or token["opt_pos"]
        elif "switch" in token or ("flag" in token and not token.get("input_path")):
            key = token.get("b64_json") or token.get("b64_str") or token["param"]
        else:
            continue
        forwarded.add(key)
        prop = props.get(key, {})
        if "default" in prop and token.get("default") != prop["default"]:
            raise ValueError(f"{name}.{key}: dispatch and schema defaults differ")
        if "default" in token and "enum" in prop and token["default"] not in prop["enum"]:
            raise ValueError(f"{name}.{key}: default outside schema enum")
    if unknown := (forwarded | guards) - props.keys():
        raise ValueError(f"{name}: unknown schema parameters {sorted(unknown)}")
    if missing := props.keys() - forwarded:
        raise ValueError(f"{name}: schema parameters not forwarded {sorted(missing)}")


def validate_catalog(schemas, dispatch):
    names = [schema["name"] for schema in schemas]
    if len(names) != len(set(names)) or set(names) != set(dispatch):
        raise ValueError("Tool schemas and dispatch must have identical, unique names")

    capabilities = runpy.run_path(str(ROOT / "tools/capabilities.py"))
    matrix = capabilities["TOOL_MATRIX"]
    if mismatch := matrix.keys() ^ dispatch.keys():
        raise ValueError(f"Capability matrix and dispatch disagree on {sorted(mismatch)}")
    routes = {}
    for schema in schemas:
        name = schema["name"]
        spec = dispatch[name]
        markets = matrix[name]["markets"]
        if not markets or not set(markets) <= set(capabilities["ALL_MARKETS"]):
            raise ValueError(f"{name}: invalid capability markets {markets}")
        if not (ROOT / "tools" / spec["script"]).is_file():
            raise ValueError(f"{name}: missing script {spec['script']}")
        validate_dispatch(schema, spec)
        command = spec["args"][0]
        if isinstance(command, str):
            route = (spec["script"], command)
            if route in routes:
                raise ValueError(f"{name} and {routes[route]} share the same CLI command: {route}")
            routes[route] = name
    return names


def catalog():
    schemas = json.loads((ROOT / "tools/tool_schemas.json").read_text(encoding="utf-8"))
    dispatch = json.loads((ROOT / "tools/tool_dispatch.json").read_text(encoding="utf-8"))
    names = validate_catalog(schemas, dispatch)
    claw = ROOT / "openclaw/openclaw.plugin.json"
    manifest = json.loads(claw.read_text(encoding="utf-8"))
    manifest["contracts"]["tools"] = names
    yield claw, json.dumps(manifest, ensure_ascii=False, indent=2) + "\n"

    hermes = ROOT / "hermes/plugin.yaml"
    tools = "".join(f"  - {name}\n" for name in names)
    manifest_text, count = re.subn(
        r"^provides_tools:\n(?:  - \w+\n)+(?=\S|\Z)",
        "provides_tools:\n" + tools,
        hermes.read_text(encoding="utf-8"),
        flags=re.M,
    )
    if count != 1:
        raise ValueError("Expected one provides_tools list in hermes/plugin.yaml")
    yield hermes, manifest_text

    docs = [
        ROOT / "README.md",
        ROOT / "REFERENCE.md",
        ROOT / "dsh/README.md",
        ROOT / "openclaw/README.md",
        ROOT / "docs/mcp.md",
    ]
    for path in [*docs, *sorted((ROOT / "docs").glob("*-integration*.md"))]:
        text = path.read_text(encoding="utf-8")
        if path.name == "REFERENCE.md":
            table = text.split("<summary>完整工具列表", 1)[1].split("</details>", 1)[0]
            documented = []
            for section in table.split("#### ")[1:]:
                title, rows = section.split("\n", 1)
                tools = re.findall(r"^\| `(\w+)` \|", rows, re.M)
                documented.extend(tools)
                text = re.sub(rf"^\| {re.escape(title)} \| \d+ \|", f"| {title} | {len(tools)} |", text, flags=re.M)
            if sorted(documented) != sorted(names):
                raise ValueError("List each schema exactly once in REFERENCE.md")
        yield (
            path,
            re.sub(
                r"\b\d+(?= (?:个(?:分析|模型)?工具|个 tool|个 handler|工具全量|tools\b|handlers\b|个）</summary>))",
                str(len(names)),
                text,
            ),
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    stale = []
    for path, expected in list(catalog()):
        if path.read_text(encoding="utf-8") != expected:
            stale.append(str(path.relative_to(ROOT)))
            if not args.check:
                path.write_text(expected, encoding="utf-8")
    if args.check and stale:
        raise SystemExit(f"Run python scripts/sync-tool-catalog.py to update {', '.join(stale)}")


if __name__ == "__main__":
    main()
