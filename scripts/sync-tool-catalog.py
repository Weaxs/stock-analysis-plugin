"""Derive host tool lists and documentation counts from the shared schemas."""

import argparse
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def catalog():
    schemas = json.loads((ROOT / "tools/tool_schemas.json").read_text(encoding="utf-8"))
    names = [schema["name"] for schema in schemas]
    dispatch = json.loads((ROOT / "tools/tool_dispatch.json").read_text(encoding="utf-8"))
    if len(names) != len(set(names)) or set(names) != set(dispatch):
        raise ValueError("Tool schemas and dispatch must have identical, unique names")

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
