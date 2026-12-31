# Stock Analysis Plugin
[![Indexed on TensorBlock MCP Index](https://mcp-index.tensorblock.co/v1/servers/github-weaxs-stock-analysis-plugin-421b2972/badge.svg)](https://www.tensorblock.co/mcp/servers/github-weaxs-stock-analysis-plugin-421b2972)

[![npm](https://img.shields.io/npm/v/stock-analysis-plugin?label=npm&logo=npm)](https://www.npmjs.com/package/stock-analysis-plugin)
[![PyPI](https://img.shields.io/pypi/v/stock-analysis-plugin?label=pypi&logo=pypi&logoColor=white)](https://pypi.org/project/stock-analysis-plugin/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Python](https://img.shields.io/badge/python-%3E=3.10-blue?logo=python&logoColor=white)](https://www.python.org/)

[简体中文](README.md) · [English](README.en.md)

Use your AI assistant to check quotes, read financial statements, screen stocks and backtest strategies. Revisit an investment thesis when new results come in.

Covers mainland China, Hong Kong, the US, Japan, South Korea and Taiwan. Basic quotes need no API key. Browse the [tool catalog](REFERENCE.md#工具列表) and [research skills](REFERENCE.md#skills-一览) in Chinese.

[Quick start](#quick-start) · [Worked examples](#worked-examples) · [Dashboard](#dashboard)

![Stock dashboard in dsh with sample data](https://raw.githubusercontent.com/Weaxs/stock-analysis-plugin/main/docs/images/dsh-dashboard-light.png)

*The dsh dashboard shows sample data. Pi Roam also offers a local dashboard.*

## Worked examples

These results are rounded from Python CLI runs on 2026-12-31. Run the commands from a checkout with dependencies installed. Quotes change and providers may revise historical data.

**Did Kweichow Moutai’s operating cash flow keep pace with earnings?**

Operating cash flow fell from CNY 1.04 per yuan of consolidated profit in 2024 to CNY 0.72 in 2025. Both declined, but cash flow fell faster.

<details>
<summary>Show data and commands</summary>

| FY | Consolidated net income (CNY bn) | Operating cash flow (CNY bn) | Cash flow / income |
|---|---:|---:|---:|
| 2023 | 77.52 | 66.59 | 0.86× |
| 2024 | 89.33 | 92.46 | 1.04× |
| 2025 | 85.31 | 61.52 | 0.72× |

Annual figures from yfinance include noncontrolling interests in net income. Ratios use unrounded amounts.

```bash
python tools/stock_data.py financials 600519 --annual --periods 3 --include-dcf-inputs
```

</details>

**Among the five largest A-shares passing a P/E screen of 5–15 and the default filters, which had ROE above 20%?**

Of 5,587 stocks scanned, 199 passed. Checking annual reports for the top five by market cap left three above the ROE threshold — CATL, Zijin Mining and Eoptolink.

<details>
<summary>Show data and commands</summary>

| Company | Symbol | Trailing P/E | FY2025 ROE |
|---|---|---:|---:|
| China Construction Bank | 601939 | 8.71 | 9.25% |
| CATL | 300750 | 11.39 | 21.42% |
| Zijin Mining | 601899 | 9.25 | 27.91% |
| Wanhua Chemical | 600309 | 11.39 | 11.57% |
| Eoptolink | 300502 | 14.87 | 53.18% |

The snapshot did not identify a quote provider or quote time. Save this as `value.yaml`. On a new run, substitute the five symbols returned by the screen.

```yaml
filters: {pe_min: 5, pe_max: 15}
sort_by: market_cap
sort_order: desc
```

```bash
python tools/screener.py screen --market A --top 5 --config value.yaml
for symbol in 601939 300750 601899 600309 300502; do
  python tools/stock_data.py financials "$symbol" --annual --periods 2
done
```

</details>

**Did the RSI oversold strategy beat holding Moutai in 2024?**

The strategy returned **+13.44%** after costs with a **−16.32%** maximum drawdown. Buy and hold returned **−6.24%** before costs. Only 3 of 6 trades were profitable. One year of trades tells us little about long-term performance.

<details>
<summary>Show data and commands</summary>

The [strategy](strategies/examples/rsi_oversold.yaml) requires RSI(14) below 30 and a volume ratio above 1. Orders execute at the next open with 0.1% slippage and 0.025% commission per side plus 0.05% stamp duty on sales.

Buy and hold was calculated separately from the same baostock forward-adjusted closes for 2024-01-02 through 2024-12-31 using `1411.3962 / 1505.3003 − 1`.

```bash
python tools/backtest.py run strategies/examples/rsi_oversold.yaml 600519 --start 2024-01-01 --end 2025-01-01
```

</details>

## Quick start

Install **Python 3.10 or later**. Choose the plugin for your existing client below. For a watchlist alongside your chat, use dsh Desktop, dsh Web or Pi Roam. To get JSON directly from a terminal, see the [standalone CLI examples](REFERENCE.md#独立-cli-使用).

| Client | Install | Finish setup |
|---|---|---|
| [Pi Agent](docs/pi-integration.md) | `pi install npm:stock-analysis-plugin` | Restart Pi and check `/skills`. |
| [Hermes Agent](docs/hermes-integration.md) | Run `python -m pip install stock-analysis-plugin` in Hermes’ Python environment. | Add `stock-analysis` to the `plugins.enabled` list in `~/.hermes/config.yaml`. Restart Hermes. |
| [OpenClaw](docs/openclaw-integration.md) | `openclaw plugins install npm:openclaw-stock-analysis` | Run `openclaw plugins inspect stock-analysis --runtime --json`. In the directory shown as `installPath`, run `node scripts/setup-python.mjs`. |
| [Pi Roam](pi/roam/README.md) | Install the Pi plugin on the Roam host first. | Run `pi-roam plugin install "$HOME/.pi/agent/npm/node_modules/stock-analysis-plugin"`. For custom paths, check `pi list`. |
| [DeepSeek Harness (dsh)](dsh/README.md) | For Desktop, run `dsh plugin --profile desktop add dsh-stock-analysis`. | Replace `desktop` with your active profile if different. Restart the client. If pnpm skipped setup, see [Python setup](dsh/README.md#python-运行时). |
| [Claude Desktop / Cursor / WorkBuddy](docs/mcp.en.md) | `python -m pip install stock-analysis-plugin` | Configure the client to launch `stock-analysis-mcp` and reload it. |

### Verify installation

Start a new chat and check the tool calls.

1. **Without a market data connection** — “Call `get_market_capabilities` with `market=A` and list the supported A-share tools.”
2. **Live quote** — “Call `get_quote` for Kweichow Moutai (600519). Show the price, percentage change, quote time and source.” Outside trading hours you may see the last completed session’s close.

If the tool is missing, check that the plugin is enabled and restart the client. For `ModuleNotFoundError`, check the Python environment used by the plugin. If only quotes fail, check the provider and network.

## Questions to try

> How does Tencent make money? What changed most in its latest report? Separate facts from interpretation, cite sources and tell me what to check next quarter.

Follow up with “I want to know whether gaming revenue growth can last. What should I track?”

| Task | Ask your assistant |
|---|---|
| Watchlist | What changed today for 600519, 00700.HK and AAPL? Separate the trading sessions and flag changes that could affect my thesis. |
| Thesis review | I expect operating cash flow to improve. Compare the last two comparable reports and identify evidence against my view. |
| Screening | Find A-shares above CNY 10 billion in market cap with a P/E between 0 and 30. Rank the top ten by revenue growth. |
| Shareholder returns | Check dividends paid, shares retired and equity awards. How did shares outstanding and EPS change? |
| Trade review | Compare my trades with buying and holding or investing regularly over the same dates. |
| Valuation | What growth does Moutai’s price imply in a reverse DCF? Compare it with the past three years. |
| Earnings quality | Check CATL’s cash conversion, accruals, receivables growth and short-term debt coverage. |
| ETF overlap | Which holdings overlap most across my CSI 300, consumer and liquor ETFs? |
| Market close | How many A-shares rose or fell today? Which sectors led? Compare with yesterday. |
| Backtesting | Test an RSI bounce on Moutai in 2024. Show trades, drawdown and returns after costs. |
| Portfolio risk | My portfolio is 60% Apple and 40% Microsoft. How much would each contribute to losses if they fell 10% and 5% respectively? |

For follow-ups, save your thesis and baseline in a client with memory or paste them into the next chat.

## Markets

| Mainland China | Hong Kong | US | Japan | South Korea | Taiwan |
|---|---|---|---|---|---|
| `600519` | `00700.HK` | `AAPL` | `7203.T` | `005930.KS` | `2330.TW` |

Coverage varies. Check quote times, currencies and price adjustments before comparing markets. See [data sources](docs/data-sources.md).

## Dashboard

Open the stock dashboard in dsh Web or Desktop and add up to 30 symbols by name, pinyin or code. In dsh or a Pi Roam Coding session, use the **+** menu to open the watchlist next to your chat. It shares symbols with the full dashboard on that host.

Filter movers, compare returns and correlations for two to six symbols, or expand a row to review financials and upcoming events. Fundamental comparisons cover mainland China, Hong Kong and the US. See the [dsh guide](dsh/README.md) and [Pi Roam guide](pi/roam/README.md).

## Troubleshooting and reference

If the dashboard disappears after a dsh upgrade, check the active profile and plugin compatibility, update the plugin and restart dsh.

The [MCP guide](docs/mcp.en.md) is available in English. Further documentation in Chinese covers [optional providers](REFERENCE.md#可选配置), [backtesting](REFERENCE.md#策略回测), [troubleshooting](REFERENCE.md#常见问题) and [development](REFERENCE.md#参与开发). Read [AGENTS.md](AGENTS.md) before contributing.

## Acknowledgements

Thanks to [daily_stock_analysis](https://github.com/ZhuLinsen/daily_stock_analysis) for research workflow ideas, [AKShare](https://github.com/akfamily/akshare), [yfinance](https://github.com/ranaroussi/yfinance) and [Longport](https://open.longportapp.com/) for market data access, and [exchange-calendars](https://github.com/gerrymanoim/exchange_calendars) for trading calendars.

## License

[MIT](LICENSE)
