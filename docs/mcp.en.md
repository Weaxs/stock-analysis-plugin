# MCP setup for Claude Desktop, Cursor and WorkBuddy

[简体中文](mcp.md) · [English](mcp.en.md)

## Install from PyPI

Use Python 3.10 or newer. No checkout or Node.js installation is required.

```bash
python -m pip install stock-analysis-plugin
```

Add the following to your client's MCP configuration. If you already have an `mcpServers` object, add only its new `stock-analysis` entry. The client starts the process for you.

```json
{
  "mcpServers": {
    "stock-analysis": {
      "command": "stock-analysis-mcp"
    }
  }
}
```

| Client | Configuration |
|---|---|
| Claude Desktop | Settings → Developer → Edit Config (`claude_desktop_config.json`) |
| Cursor | `~/.cursor/mcp.json` or `.cursor/mcp.json` in your project |
| WorkBuddy | `~/.workbuddy/mcp.json` or `.workbuddy/mcp.json` in your project |

Reload the client and start a new chat. Ask it to call `get_market_capabilities` with `market=A`. Check the returned list of supported tools, then call `get_quote` for `600519` to check market data access.

If the command cannot be found, run `command -v stock-analysis-mcp` (macOS/Linux) or `where.exe stock-analysis-mcp` (Windows) in the installation environment. Use the resulting absolute path as `command`. Escape Windows backslashes as `\\` in JSON.

Basic quotes need no API key. Pass optional provider credentials only through environment variables.

## Run from source

Run `npm ci` in the checkout to create the Python environment and install dependencies. Replace the server entry with the following, editing both absolute paths. On Windows use `.venv\Scripts\python.exe`.

```json
{
  "mcpServers": {
    "stock-analysis": {
      "command": "/path/to/stock-analysis-plugin/.venv/bin/python3",
      "args": ["/path/to/stock-analysis-plugin/mcp_host/server.py"]
    }
  }
}
```

## Tool loading

The default exposes the full catalog. To limit initial tool definitions, add `"args": ["--profile", "core"]` for common tools or `"args": ["--discovery"]` to start with `stock_tool_search`. For source installs, append these arguments after the script path. Discovery requires a client that refreshes the tool list. Neither mode restricts execution permissions.

## Protocol and testing

The server uses JSON-RPC over stdio. Skills are exposed as prompts and their reference files as read-only resources. Tool execution failures return `isError: true`. From a development checkout with test dependencies installed, run:

```bash
.venv/bin/python -m pytest tests/test_mcp_integration.py -v
```

See the [protocol notes in Chinese](mcp.md#行为说明) or return to the [English README](../README.en.md).
