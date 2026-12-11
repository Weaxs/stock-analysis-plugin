# Stock Analysis — OpenClaw Plugin

A股 / 港股 / 美股 / 日股 / 韩股 / 台股 行情、技术分析、筛选与回测。OpenClaw Gateway 加载后即可在对话中调用 75 个工具。

## 安装

```bash
openclaw plugins install npm:openclaw-stock-analysis
openclaw plugins inspect stock-analysis --runtime --json   # 记下 installPath
cd <installPath> && node scripts/setup-python.mjs
```

同一份包也以 `@weaxs/openclaw-stock-analysis` 发布；ClawHub 上只有这个 scoped 名（`clawhub:@weaxs/openclaw-stock-analysis`）。

或从源码（仓库根目录）：

```bash
npm install
```

将这个检出中的 `openclaw/` 绝对路径追加到 `plugins.load.paths`，再重启 Gateway。见[源码安装指南](https://github.com/Weaxs/stock-analysis-plugin/blob/main/docs/openclaw-integration.md#方式三源码--内置-plugin)。

### Python 运行时

工具实际逻辑在 `tools/*.py`，依赖 `akshare`、`pandas`、`numpy`、`requests`。对已安装的插件，`scripts/setup-python.mjs` 会在安装目录下的 `node_modules/.stock-analysis-python/.venv` 创建环境并装好依赖，要求 Python 3.10+。OpenClaw 安装插件时不执行 `postinstall`，所以安装或升级后请运行一次该脚本；源码安装时由仓库根 `npm install` 自动执行。

如果创建环境失败，解决 Python 或依赖问题后，进入 `openclaw plugins inspect stock-analysis --runtime --json` 返回的 `installPath` 重跑 `node scripts/setup-python.mjs`。如需手动创建环境，见[接入指南 · Python 依赖安装失败](https://github.com/Weaxs/stock-analysis-plugin/blob/main/docs/openclaw-integration.md#python-依赖安装失败)。

## 工具与 Skills

75 个工具覆盖行情与基金净值、技术分析与 K 线形态、资金流与板块、估值/股东/ETF/股息、公告与 SEC、多因子选股、策略回测、市场复盘、新闻舆情、持仓风险与调仓计算。完整列表见[主仓库 README · 工具列表](https://github.com/Weaxs/stock-analysis-plugin#工具列表)，Skills 见 [Skills 一览](https://github.com/Weaxs/stock-analysis-plugin#skills-一览)。

## 其他宿主

同一套工具也以 Pi Agent extension、Hermes plugin、DeepSeek Harness (dsh) plugin 和 MCP stdio 服务器形式分发，见[主仓库 README · 快速开始](https://github.com/Weaxs/stock-analysis-plugin#快速开始)。
