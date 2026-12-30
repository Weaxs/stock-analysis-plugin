# 股票分析插件 · stock-analysis-plugin
[![Indexed on TensorBlock MCP Index](https://mcp-index.tensorblock.co/v1/servers/github-weaxs-stock-analysis-plugin-421b2972/badge.svg)](https://www.tensorblock.co/mcp/servers/github-weaxs-stock-analysis-plugin-421b2972)


[![npm](https://img.shields.io/npm/v/stock-analysis-plugin?label=npm&logo=npm)](https://www.npmjs.com/package/stock-analysis-plugin)
[![PyPI](https://img.shields.io/pypi/v/stock-analysis-plugin?label=pypi&logo=pypi&logoColor=white)](https://pypi.org/project/stock-analysis-plugin/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Python](https://img.shields.io/badge/python-%3E=3.10-blue?logo=python&logoColor=white)](https://www.python.org/)

找出自选股里值得关注的变化，核对证据，复查当初关注一家公司的理由。支持 Pi、Hermes、OpenClaw 和 DeepSeek Harness。Claude Desktop、Cursor 和 WorkBuddy 可以通过 MCP 接入。

> 帮我看一下贵州茅台最近两年的财报。营收和净利润分别涨了多少？经营现金流跟得上吗？列出报告期和数据来源，查不到的地方留空。

## 快速开始

准备好 **Python 3.10 或更高版本**，然后选你正在用的客户端。查基础行情无需申请 API Key。

| 你在用 | 安装 | 详细说明 |
|--------|------|----------|
| Pi Agent | `pi install npm:stock-analysis-plugin` | [Pi 接入指南](docs/pi-integration.md) |
| Hermes Agent | `python -m pip install stock-analysis-plugin` | [Hermes 接入指南](docs/hermes-integration.md) |
| OpenClaw | `openclaw plugins install npm:openclaw-stock-analysis` | [OpenClaw 接入指南](docs/openclaw-integration.md) |
| Pi Roam（本地看板） | 与 Pi Agent 共用 npm 包，安装后运行 `pi-roam plugin install "$HOME/.pi/agent/npm/node_modules/stock-analysis-plugin"` | [Roam 接入指南](pi/roam/README.md) |
| DeepSeek Harness (dsh) | `dsh plugin --profile <profile> add dsh-stock-analysis` | [dsh 插件说明](dsh/README.md) |
| Claude Desktop / Cursor / WorkBuddy（MCP） | `python -m pip install stock-analysis-plugin`，运行 `stock-analysis-mcp` | [MCP 接入指南](docs/mcp.md) |

**用 dsh** 时，把 `<profile>` 换成实际使用的配置名，例如桌面端用 `desktop`。装好后重启对应的客户端。dsh 和 OpenClaw 可能会跳过 Python 安装脚本，遇到缺少模块的提示，请按上表的接入指南补装依赖。

重新打开对话，可以从一家熟悉的公司开始。

> 腾讯靠什么赚钱？最近一次财报中哪项变化最重要？把事实和推断分开，列出数据来源，并告诉我下次财报该验证什么。

继续问「我主要关心游戏收入能否持续增长，帮我拟定跟踪条件」。确认后由支持记忆的宿主保存。下次问「原来的判断还成立吗？」即可按原口径复核。没有记忆时，请保存助手给出的条件和基线，下次一并提供。

## 可以这样问

| 想做什么 | 直接发给助手 |
| --- | --- |
| 今日变化 | 我的自选是 600519、00700.HK、AAPL。今天最值得关注哪几件事？按当地交易时段区分，说明哪些变化可能影响原判断。 |
| 追踪判断 | 我关注的原因是经营现金流改善。用最近两次已披露的同口径数据复核，列出反证和下一步验证条件。 |
| 选股 | 从 A 股里找市值超过 100 亿元、PE 在 0 到 30 之间的公司，按近一年营收增速列出前十家。 |
| 股东回报 | 查年报核对已付股息、回购注销和股权激励，算算流通在外股数和每股收益怎么变了。 |
| 决策复盘 | 用我给的买卖日期和行情，比较这笔交易与同期持有、定投的收益，列出持有期间最有利和最不利的波动。 |
| 估值反推 | 用反向 DCF 反推贵州茅台当前股价隐含了多少年化营收增速，并和过去三年实际增速对比。 |
| 财报排雷 | 检查宁德时代最新财报的现金转化、应计利润、应收增速差和短债覆盖，列出需要留意的风险点。 |
| 持仓穿透 | 我持有沪深 300 ETF、消费 ETF 和白酒 ETF，穿透底层持仓看前十大重叠个股占比是多少。 |
| 盘后复盘 | 今天 A 股上涨和下跌的股票各有多少？哪些行业领涨？和昨天比有什么变化？ |
| 回测 | 用 RSI 超卖反弹策略回测茅台 2024 年的表现。列出交易次数、最大回撤和扣费后收益，再和买入持有比较。 |
| 组合风险 | 假设组合里苹果占 60%，微软占 40%。如果两只股票分别下跌 10% 和 5%，各自会给组合带来多少损失？ |

## 支持的市场

| A 股 | 港股 | 美股 | 日股 | 韩股 | 台股 |
| --- | --- | --- | --- | --- | --- |
| `600519` | `00700.HK` | `AAPL` | `7203.T` | `005930.KS` | `2330.TW` |

各市场能查到的数据不同。行情可能有延迟，跨市场比较时请留意报价时间、币种和复权方式。详见[数据源与数据口径](docs/data-sources.md)。

## dsh 股票仪表盘

在 Web 或桌面端打开侧栏的「股票仪表盘」，点「添加」，输入名称、拼音或代码。最多可以添加 30 只自选股。点「今天看什么？」复核重要变化，或展开一行选择「跟踪投资逻辑」。支持会话草稿的宿主会预填问题，确认后再发送。

想边聊边看行情？在 dsh 对话右侧栏的「+」菜单选「自选股」，或在 [Pi Roam](pi/roam/README.md) 的 Coding 会话里点「+」→「股票分析」。点个股旁的折线图标生成研究问题，展开详情可移出自选。右上角的箭头打开完整仪表盘。侧栏与同一宿主的完整页面共用自选股。

![dsh 股票仪表盘：六市场指数、自选涨跌分布和个股详情（浅色主题，示例数据）](https://raw.githubusercontent.com/Weaxs/stock-analysis-plugin/main/docs/images/dsh-dashboard-light.png)

点击「上涨」「下跌」或「异动」筛选当前分组的自选股，切换到「阶段表现」查看今日和近 5、10、20 日涨跌幅。展开个股可放大走势、查看每日数据，或在「更多」中管理分组、设置提醒和移出自选。

在完整仪表盘点「对比」，选 2 至 6 只标的查看同起点走势和收益率相关性。展开个股，点「财务与日历」查看财报分红日期、估值分位和年度财务趋势。估值分位支持 A 股、港股和美股，财报日历另支持日股。韩股和台股日历仅展示分红事件。

dsh 和 Pi Roam 的完整仪表盘支持 A 股、港股和美股研究。选中 2 至 6 只股票后点「基本面对比」，或展开个股，在「财务与日历」里查看财务质量、盈利归因、反向 DCF 和事件研究。[数据口径与操作说明](dsh/README.md#个股研究)

在 macOS 桌面端，按住「行情」标题或旁边的空白处就能拖动窗口。[查看刷新频率和自选股保存位置](dsh/README.md#股票仪表盘web--desktop)

## 常见问题

**升级 dsh 后，侧栏里的股票仪表盘消失了？**

先确认插件装在当前 profile，再到插件管理页查看兼容性提示。旧版插件可能限制了 dsh 版本，更新插件后重启客户端。

**查不到行情，还是 Python 没装好？**

如果提示 `ModuleNotFoundError`，先检查插件使用的 Python 环境。如果只有个别市场没有报价，先检查数据源和网络。[查看排查步骤](REFERENCE.md#常见问题)

## 进阶用法

- <a id="可选配置"></a>[可选配置](REFERENCE.md#可选配置) · 增加备用数据源，启用新闻搜索、舆情或 SEC 数据。
- <a id="skills-一览"></a>[27 个 Skills](REFERENCE.md#skills-一览) · 按分析方法选择工作流。
- <a id="工具列表"></a>[83 个工具](REFERENCE.md#工具列表) · 按用途查找工具名和功能说明。支持[产业链成本传导与跨市场历史溢价](skills/stock-analysis/references/stateless-analysis.md#产业链敞口与成本传导)。
- <a id="策略回测"></a>[策略回测](REFERENCE.md#策略回测) · 从一个完整的 YAML 示例开始。
- <a id="独立-cli-使用"></a>[独立 CLI 使用](REFERENCE.md#独立-cli-使用) · 在终端运行 Python 命令，读取 JSON 输出。

## 参与开发

从[开发指南](REFERENCE.md#参与开发)了解项目结构、测试命令和 CI 配置。提交改动前请阅读 [AGENTS.md](AGENTS.md)。

## 致谢

- [daily_stock_analysis](https://github.com/ZhuLinsen/daily_stock_analysis) — A 股每日分析工具，本项目的综合分析流程参考了其设计思路
- [akshare](https://github.com/akfamily/akshare) — A 股数据源
- [yfinance](https://github.com/ranaroussi/yfinance) — 港股 / 美股数据源
- [longport](https://github.com/longbridge/openapi) — Longbridge OpenAPI（港股 / 美股）
- [exchange-calendars](https://github.com/gerrymanoim/exchange_calendars) — 全球交易日历

## License

MIT
