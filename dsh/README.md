# Stock Analysis — DeepSeek Harness (dsh) Plugin

A 股 / 港股 / 美股 / 日股 / 韩股 / 台股的行情、技术分析、选股与回测。作为 dsh bundle 安装到 profile 后，对话中可调用 83 个工具，并自动注册 27 个工作流和策略方法论 Skill；dsh Web / Desktop 侧栏还会多出一个「股票仪表盘」。

![dsh 股票仪表盘：六市场自选股行情、指数带、A 股涨跌分布与行业涨跌榜（深色主题）](https://raw.githubusercontent.com/Weaxs/stock-analysis-plugin/main/docs/images/dsh-dashboard-dark.png)

## 安装

```bash
dsh plugin --profile <你的profile> add dsh-stock-analysis
dsh --profile <你的profile>
```

`dsh plugin add` 是 pnpm 的薄封装：安装后 dsh 会读取本包 `package.json` 里的 `dsh.bundle.patch`，把 `cordis.patch.yml` 作为一层叠加进 profile 组合。可用 `dsh --profile <你的profile> --dump-config` 验证 layer 已生效。

插件默认允许不同版本的 dsh 加载。升级后如果旧版插件显示不兼容，请先在插件管理页更新插件，再重启 dsh。能通过版本检查不代表所有版本的接口都可用。

同一份插件也以 `@weaxs/dsh-stock-analysis` 发布；装 scoped 版时，下文配置里的包名也换成 `@weaxs/dsh-stock-analysis`。

从源码安装（本仓库根目录）：

```bash
npm install && npm run build:dsh
dsh plugin --profile <你的profile> add ./dsh
```

### Python 运行时

工具实际逻辑在 `tools/*.py`，依赖 `akshare`、`pandas`、`numpy`、`requests`。本包的 postinstall（`scripts/setup-python.mjs`）会在包目录下自动建 `.venv` 并装好依赖，前提：本机有 `python3 >= 3.10`。依赖安装失败时 postinstall 会返回非零状态，避免 pnpm 缓存未装完整的 `.venv`；解决安装问题后重新安装插件即可。

注意：dsh profile 使用 pnpm 且默认不执行第三方包的安装脚本。如 postinstall 被跳过，请在 profile 的 `pnpm-workspace.yaml` 中允许：

```yaml
allowBuilds:
  "dsh-stock-analysis": true
```

如果 venv 最终没建起来，plugin 会回退到系统 `python3`（Windows 为 `python`），此时请自行 `pip install -r tools/requirements.txt`。

## 股票仪表盘（Web / Desktop）

在对话右上角展开右侧栏，在工具页选择「自选股」（已有标签页时先点「+」），即可边聊天边看行情。侧栏与完整仪表盘共用自选股，可从侧栏跳转到完整页面。发起研究时会把问题追加到新会话草稿，不会自动发送。不提供右侧标签页接口的旧版 dsh 仍可从左侧打开「股票仪表盘」。

点「热力图」查看打开时的自选快照。按市场和行业分组，A 股缺行业时标注首个概念，缺少分类时单列。涨跌幅绝对值达到 3% 标记异动。过期或刷新失败的报价仅在有日期时展示历史涨跌幅，不触发异动。

展开 A 股、港股或美股的「财务与日历」，切到「公告 K 线」。点击圆点筛选对应日的公告，再点击标题打开原文。日 K 最多 60 根，近 90 天公告最多 200 条。港交所发布时间、SEC 接收时间和巨潮可得的非零时刻按当地常规收盘时间对齐，收盘及以后顺延。仅有日期且落在图内时，按当日或之后首根日 K 标注，不能据此判断盘前盘后。早于首根日 K 的纯日期公告、晚于末根日 K 的公告，以及披露时刻无法与交易日历对齐的公告，都保留在「全部公告」中，不在图上标点。已确定交易日的公告只标在当天；当天缺日 K 时保留交易日和原文。行情查询失败时仍可浏览已返回的公告。美股需配置 SEC_USER_AGENT。

在完整仪表盘点「对比」，选 2 至 6 只标的查看同起点走势和收益率相关性。展开个股，点「财务与日历」查看财报分红日期、估值分位和年度财务趋势。估值分位支持 A 股、港股和美股，财报日历另支持日股。韩股和台股日历仅展示分红事件。走势使用最近 30 条记录中的共同日期，首日为 100。相关性使用相邻共同日期间的本币收益率，少于 3 个区间或收益恒定时留空，达到 0.80 的组合单列。不同市场收盘时间可能不同，未换汇。

在 macOS 桌面端，按住完整仪表盘的「行情」标题或旁边的空白处可以拖动窗口。右侧的更新、刷新和添加按钮仍可点击。

支持 dsh 前端的宿主会在侧栏显示「股票仪表盘」。首屏是自选股行情表：最新价、涨跌幅、涨跌额、今日区间（振幅与昨收位置）、成交额和 30 日走势（悬停可看每日收盘与较首日涨跌），可按列排序、按市场筛选；上方展示六市场的指数点位与涨跌幅，A 股、港股和美股各自显示涨跌家数及比例条，下方可切换 A / HK / US / JP / KR / TW 查看各市场指数与交易阶段，A 股另有涨跌统计和行业领涨/领跌榜。其他市场没有用少数指数推算全市场宽度。

自选股支持按中文名/拼音模糊搜索（`/api/search`）或按代码逗号批量导入和删除，同一港股的数字代码忽略前导零并保留首次写法，去重后最多 30 只，覆盖六个市场；点击「对比」进入多选。展开一行可复核关注理由、管理分组和设置涨跌价格。价格提醒仅在当前浏览器打开仪表盘时高亮，不会后台推送。显示本地缓存、刷新失败或报价标为过期时，保留价格并暂停对应的阈值高亮。列表保存在 `$STOCK_WATCHLIST_FILE`，未配置时保存到 `$DSH_HOME/stock-analysis/watchlist.json`（`DSH_HOME` 默认为 `~/.dsh`）。文件损坏时拒绝静默覆盖。

自选股中同时存在 `399006` 和 `sz399006` 这类同号组合时，保存会使用 v2 格式（`instruments` 数组）。旧版无法读取或编辑该文件。共享文件时请同步升级仪表盘和 Python 工具。移除最后一组冲突中的任一代码后，保存自动恢复 v1（`symbols` 数组）。既有 `.index-pair.bak` 副本保留，但不再更新。

本机写入进程异常退出后，下次编辑会清理已退出进程的锁标记，再重新获取锁。无法确认持有进程状态时会保留标记。旧版空锁和清理中断留下的空锁沿用 30 秒过期规则，期间编辑可能提示文件已锁定，超过 30 秒后再次编辑会尝试移除仍为空的目录。空锁无法识别持有者，请勿与仅使用空锁的旧版同时写入同一文件。若写入持续提示文件已锁定，请先停止所有使用该文件的进程，确认没有写入后再移走自选股文件旁残留的 `.lock` 目录。

场外公募基金可用六位基金代码添加。交易所行情源均返回无报价时，自选会查询基金已披露的单位净值、净值日期和净值走势。添加股票或指数时可用交易所前缀指定市场。自选会合并裸码与其默认交易所前缀写法，更换写法时先删除原条目。`TIAA` 投顾组合显示组合名称和可获取的投顾机构信息，价格一栏标注「无统一净值」。

### 研究与跟踪

「今天看什么？」带入全部自选和本地价格阈值。各市场的盘前、盘中、复盘和休市入口只带入对应市场的标的。点击分析会通过宿主 `uiWorkspace.startSession` 打开会话，追加问题并保留已有草稿，不会自动发送。独立页面或缺少该能力的宿主回退到复制。

默认首页按行情显示触价和异动。要在首页展示已核实的跟踪结果，可由宿主运行 [watchlist-digest](../skills/watchlist-digest/SKILL.md)，将公开摘要写入独立 JSON 文件，并在启动 dsh 时用 `STOCK_WATCHLIST_DIGEST_FILE` 指向它。宿主发布时与基线提交共用锁，锁内校验版本并原子替换，避免较早的任务覆盖新摘要。摘要使用带时区的证据时间和失效时间，格式示例如下（虚构数据）。

```json
{"identityVersion":2,"expiresAt":"2026-12-19T18:00:00+08:00","alerts":[{"symbol":"600519","kind":"risk","summary":"回款放缓，需要复查应收账款","source":"三季度报告","asOf":"2026-10-30T18:00:00+08:00"}]}
```

摘要文件使用 `identityVersion: 2` 与 `alerts`，不同时写入 `items`。新版区分 `399006` 和 `sz399006`。读取旧版或未标版本的 `items` 时，隐藏涉及自选中 399xxx / sz399xxx 的提醒并提示重新生成，其余有效条目照常显示。旧版仪表盘无法读取新版摘要，请先升级仪表盘再切换发布格式。

仪表盘只读当前自选的摘要，按逻辑失效（`invalidated`）、新增风险（`risk`）、事件（`event`）、触价和普通异动排序。展开查看来源与时间。摘要过期或损坏时提示并继续显示行情。调度、保存规则、写摘要和通知由宿主负责。

### 数据如何更新

数据由插件后台常驻预热：Web 路由注册后即开始按固定任务表调用现有 CLI（`stock_data.py quotes/market_indices/klines/sector_rankings/market_stats` 与 `trading_calendar.py phase`），最多 4 个 Python 进程，后台刷新最多占用 3 个。交互查询占满 4 个进程时，已有刷新任务排队则优先使用下一个空位。刷新任务按优先级排队（报价 > 指数 > 走势 > 行业/统计）；同一轮到期的自选股与 A 股指数报价合并为一个 `quotes` 进程，走势按市场合并为每个市场一个 `klines` 进程，单只失败只影响该行，结果留在内存缓存。刷新节奏随各市场交易阶段变化：交易时段有页面打开时报价与指数约 30 秒、行业 1 分钟、全 A 统计 2 分钟；无人查看时放宽到 5–10 分钟；收盘后 30–60 分钟一次。失败保留上次成功值并标注，重试间隔按 1、2、4… 分钟退避。页面只轮询内存快照 `/api/snapshot`（有后台任务时 1.5 秒，否则 15 秒，页面不可见时停止），并在浏览器本地缓存 24 小时，打开即显示上次数据；「刷新」会让所有数据立即重新获取。不调用包含财务、新闻、风险等完整采集的 `run_watchlist_analysis`。对比接口 `/api/comparison` 复用自选走势缓存，`/api/fundamentals` 仅在打开个股对应标签时查询。接口只接受预设操作，不开放任意 Python 脚本或参数。

前端由 `dsh/client.ts`、`dsh/dashboard.ts` 和 `dsh/web/`（`app.ts` + HTML/CSS）组成，均为 TypeScript，`npm run build:dsh` 将浏览器端编译为 IIFE 输出到 `dist/`；它不增加或改变四宿主共享的 83 个模型工具。源码或 manifest 改动后重新运行 `npm run build:dsh` 并重装/重启对应 profile。

交易阶段按交易所当天的开收盘和午休时刻判定，适用时会识别提前收市。休市日不列交易时段；CLI 在交易日没有实际时段可用时用常规时段估算，并返回 `sessions_estimated: true`。A 股涨跌分布分别显示数据所属交易日（无法识别时为「日期未知」）和看板更新时间。

页脚显示当前插件版本。从 npm 安装时，打开看板会查询 `latest`，成功结果缓存 1 小时，失败后约 30 秒重试。点「刷新」会同时查行情和版本。默认先查 npm 官方源，失败后回退到 npmmirror。设置 `npm_config_registry` 可以指定使用的注册表。

有新版时，页头会显示「新版本 ↑ vX」。点击可打开 dsh 插件详情，在版本区块点「更新」。宿主没有插件页时会打开 GitHub 发布页。源码或本地路径安装不检查更新。

## 按需工具发现

dsh 0.3.0-rc.2 通过 `AgentToolRegistry` 为每个 Agent 单独加载工具，0.2.2 沿用 `when` 条件。原生模式下，首次请求只提供 `stock_tool_search` 和其他插件的工具。搜索 `get_quote` 并设置 `limit: 1` 后，下一次请求会增加 `get_quote`，其他 Agent 的工具列表保持不变。

按需发现只控制工具加载，不改变 83 个分析工具的名称、参数和输出。搜索支持中文描述、英文关键词或确切工具名，例如 `财务`、`get_quote`、`run_backtest`；命中工具在下一次模型请求提供完整 schema，再按原名调用。默认最多加载 5 项，`limit` 可设 1 到 20；无匹配返回空列表。

加载集合按 Agent 隔离，搜索和回退均保留宿主已有的工具权限限制。搜索入口被禁止或移除时，下一次请求保留原先已授权的完整股票工具目录。旧版缺少相关接口时保持全量暴露；PTC / both 模式沿用宿主生成的 SDK，不做发现过滤。加载集合在本次运行中保留，恢复会话或重载插件后需重新搜索。

如需关闭发现，在 profile 中本插件条目的配置中设置：

```yaml
- name: "dsh-stock-analysis"
  config:
    toolDiscovery: false
```

这里的 `stock_tool_search` 是 dsh 适配器的目录控制工具，作用类似 Pi/Hermes/OpenClaw 的宿主发现入口，不增加共享 Python 分析能力，也不执行分析。

## 工具与 Skills

83 个工具覆盖行情与基金净值、宏观利率与汇率基准、技术分析与 K 线形态、资金流与板块、估值/股东/ETF/股息、公告与 SEC、多因子选股、策略回测、市场复盘、新闻舆情、持仓风险与调仓计算。完整列表见[主仓库 README · 工具列表](https://github.com/Weaxs/stock-analysis-plugin#工具列表)，Skills 见 [Skills 一览](https://github.com/Weaxs/stock-analysis-plugin#skills-一览)。

## 其他宿主

同一套工具也以 Pi Agent extension、Hermes plugin、OpenClaw plugin 和 MCP stdio 服务器形式分发，见[主仓库 README · 快速开始](https://github.com/Weaxs/stock-analysis-plugin#快速开始)。
