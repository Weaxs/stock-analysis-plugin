# 工具行为与可靠性

本文说明各工具输出字段的语义、部分失败与缺失数据的处理方式，以及命令预算和分析质量验证。工具清单见 [README · 工具列表](../README.md#工具列表)。

## 回测诊断与自选股

`run_backtest` 在 `price_basis_by_symbol` 逐项返回复权口径，基准比较成功时另列 `benchmark.price_basis`。同一序列出现混合或无效的复权标记会报错，缺整列时保留旧输入并标记 `unspecified_provider_basis`。组合内或与基准的口径不同、无法核实时，`warnings` 列明涉及的标的与口径。收益计算沿用输入价格，不自动换算股息和拆股。

事件研究和因子研究按指数目录识别市场，取数前会拒绝目录外的 `^` 指数。Yahoo 返回目录内价格指数的原始点位（`adjusted=none`），股票则采用总回报口径（`total_return`）。

- 事件研究可将 `0700.HK` 与同市场的 `^HSI` 比较，不能将 `AAPL` 与 `^HSI` 比较。代码模式保留股票与基准各自的 `price_basis`，口径不同时给出警告。稳健性验证也会提示基准口径差异或缺失。
- 因子研究要求所有标的市场相同、价格口径一致。Yahoo 的 `0700.HK` 与 `^HSI` 口径不同，不能放入同一组。

回测按卖出记录统计平仓样本。少于 5 笔时保留原始指标和止损比例，暂停策略优劣评价、失败归因和调参建议。无有效亏损样本时盈亏比不可估计。止损以实际退出原因为准，仅在旧记录缺少原因且策略明确设置止损时才用收益率推断。纯配置组合不根据再平衡胜率推断入场信号质量。

`backtest.py evaluate` 刷新基础诊断。若原报告含高级诊断，少于 5 笔卖出时刷新并标注 `diagnostics_source=recomputed`，卖出记录或退出原因不完整时止损比例为 `null`。其余情况标注 `diagnostics_source=saved`，因为原报告可能缺少策略参数和完整净值曲线。

Pi 的 `get_watchlist` 与 Roam 共用 `~/.pi/stock-analysis/watchlist.json`。其他宿主默认使用 `~/.dsh/stock-analysis/watchlist.json`，可通过 `DSH_HOME` 改根目录。所有宿主优先读取 `STOCK_WATCHLIST_FILE`。`run_watchlist_analysis` 与 `build_watchlist_context` 按标的去重，保留首次输入的写法，例如 `600519,sh600519,700.HK,00700.HK` 计为两只。美股同一类别的点号与连字符写法（如 `BRK.B` 和 `BRK-B`）按同一标的匹配，`BRK.A` 仍是独立标的。组合分析与回测拒绝重复持仓，调仓用持仓中首次出现的代码匹配目标权重。仪表盘、自选股读取和批量分析均保留显式指数与裸代码的区别，例如 `sz399006` 和 `399006` 使用不同的历史行情口径。

磁盘上无版本的旧文件及 v1 文件使用 `symbols`，v2 使用 `instruments`。只有同时保存同号的裸代码和显式深证指数（如 `399006` 和 `sz399006`）才写 v2。旧文件按原样读取，下次编辑时按列表内容选择格式。未知版本、两种数组混用或字段与版本不符时拒绝读取和覆盖。HTTP 和 `get_watchlist` 仍返回 `symbols`。

## 信号结算

`evaluate_signals` 遇到高低价倒置、开盘价或收盘价超出高低区间时返回 `skipped_no_data`，信号保持未结算。新结算的信号到期价等于入场价时记为 `timeout_flat`，在 `get_signal_summary.summary.timeout_flat` 中单列。胜率仍为获胜数除以全部已结算数，持平只计入分母。旧记录保留原分类。

## A 股个股查询

`get_stock_info` 保留请求中的代码。A 股基本资料、板块和适用的 ETF 净值全都不可用时返回 `error`，部分查询失败时保留查到的数据和 `warnings`。同一标的的不同代码写法共用缓存。空白资料、只有日期没有净值的记录不写入缓存，下次查询会重试。

`get_dragon_tiger` 省略 `symbol` 时按 `top` 返回全榜中的前几项。传入空白或显式指数（如 `sh000001`）会报错，`000001` 和 `sz000001` 都按平安银行过滤。

`get_fundamental_context` 在全部请求项都缺失时返回 `error`，部分缺失时保留可用数据并在 `warnings` 中列明缺失项。估值、盈利能力和增速至少需要一个有限数值，零值有效。分红需要分红方案或股权登记日。若数据源分列提供方案，`plan` 按[新浪分红表](https://vip.stock.finance.sina.com.cn/corp/go.php/vISSUE_ShareBonus/stockid/600519.phtml)的每 10 股口径列出送股、转增、税前派息和可用的进度。公告日期不作为报告期。

## 一致预期

`get_financials` 默认不查询预测。CLI 示例：

```bash
python tools/stock_data.py financials 600519 --include-consensus
python tools/stock_data.py financials AAPL --consensus-as-of 2025-10-29
```

`consensus.estimates` 按来源、指标和期间逐条返回。mean 为均值，count 为来源报告的分析师、机构或预测数量，口径因供应商而异。缺失返回 null。EPS 按每股，营收及净利润按原币金额解读，跨源比较前须核对单位、币种和会计口径。历史财报的 annual、periods 不限制预测期间。

- Yahoo 的 0q、+1q、0y、+1y 分别表示当前财季、下一财季、当前财年、下一财年。trend 是同一期间 EPS 在 7、30、60、90 天前的预测值。没有可核实的预期日期，as_of 为 null。
- A 股另列[同花顺](https://basic.10jqka.com.cn/600519/worth.html)年度 EPS 和净利润，净利润从亿元换算为元。两家独立查询，任一家可单独返回。同一财年不同样本的预测不能相加或直接平均。
- 美股配置 FISCAL_API_KEY 后优先 [Fiscal.ai Street Consensus](https://docs.fiscal.ai/docs/api-reference#street-consensus)，取不到当前预期时回退 Yahoo。展示该来源时保留 [Data provided by Zacks Investment Research, Inc., www.zacksdata.com](https://www.zacksdata.com)。
- consensus_as_of 自动开启历史查询，仅接受不晚于 UTC 当天的日期。A 股按以下年度口径查询。美股 Fiscal.ai 对每个 periodId、指标保留截止日当日或之前的最后变更，核对实际 as_of 和订阅覆盖。可能包含已结束的报告期，不能视为当时仍在预测。日期仅限制 consensus，其他财报字段仍是当前查询结果。历史失败不切换到当前数据。
- [米筐 RQData](https://www.ricequant.com/doc/rqdata/python/alternative-data) 配置 RQDATAC_CONF 后查询截止日及此前 30 天。用 report_range=3，取截止日内已入库的最新交易日快照。该快照缺财年或预测值时不回填更早的预测。以 report_year_t 加 1、2、3 还原预测财年。as_of 取快照日与已返回入库日期中最晚者，晚于截止日则排除。未提供入库时间时只能按供应商快照日期判断。EPS 为元/股，营收和净利润保留供应商数值，unit=provider_native 时须核实金额单位，不可直接和元比较。
- [Tushare report_rc](https://tushare.pro/document/2?doc_id=292) 配置 TUSHARE_TOKEN 后按截止日及此前 179 天重建。只用同一股票的 YYYYQ4 年度预测，入库及更新时间按上海时区判断。研报日期和数据更新时间均须可确认且不晚于截止日。每机构、每财年取最新一份，按指标剔除缺失值后等权平均，count 是参与该指标的机构数，as_of 为参与样本中最晚的报告或更新时间。EPS 为元/股，营收和净利润由万元换算为元。触及单次 3000 条上限时丢弃不完整样本并提示。method=reconstructed 仅代表可查研报样本，不可认作存档的一致预期。
- A 股当前查询会附带上述已配置来源，按来源保留结果。历史查询不调用 Yahoo 或同花顺的当前预期。未指定日期时国内预测按上海日期查询。
- fetched_at 仅是采集时间。部分失败查看 consensus.warnings、consensus.error 或顶层 financials_error。财务摘要与预期均失败时 CLI 非零退出。截止日格式无效也非零退出。

## 趋势研究

`trend_temperature` 是独立趋势温度指标：`(EMA20-EMA60)/ATR14`，ATR 使用包含跳空的真实波幅简单均值。附分数、EMA差方向 `direction`、七档研究标签、前一期信息、数据日期和价格口径；`validation_status=not_validated`，真实股票试验未支持默认温度交易映射。方向按零轴计算，“平”标签不代表零方向；默认需 60 根预热，零 ATR 或坏行情返回不可用。±0.5/±1.5/±3 的分档尚未校准，不是趋势动物公式、肥尾指标、上涨概率或自动买卖信号，也不修改原综合评分。无需个人持仓存储；[公式、边界及回测说明](../skills/bull-trend/references/trend-temperature.md)。

月度右侧趋势策略，通过 `analyze_trend_strategy(symbols, ...)` 调用：月初200日线上行入场、真实旧仓优先、63日波动预算；[输入格式与完整规则](../skills/bull-trend/references/monthly-trend-strategy.md)。扩展及历史样本尚未通过完整效果门槛；直接提供股票代码即可自动取日K，输出信号与预算计划；实际成交/股数和共享资金回测另行核实，不自动保存持仓或下单。

趋势研究另返回 `trend_horizons`（daily、建议count=360）：21/63/252根日K过去对数收益，在月初首根有效日K收盘观察并保持；显示期限组成、方向及观察日期，不强凑七档。与回测 `monthly_momentum` 共用计算，仍为 `not_validated`；[方法、预热与验证局限](../skills/bull-trend/references/trend-horizons.md)。

市场只约束新开仓的三期限实验可运行 [market_trend.py](../skills/bull-trend/scripts/market_trend.py)，输入带预热的个股/同市场宽基daily OHLCV JSON，复用同一Python核心。月度入场、次日开盘、已有持仓按个股趋势退出；不会自动保存持仓或下单。[使用与当前验证边界](../skills/bull-trend/references/trend-horizons.md#市场环境入场实验)。

## 自选股批量分析、信号与筛选

批量自选股分析和摘要的 `success` 表示至少获取了有效行情价格、K 线收盘价或技术评分；全部关键数据失败时计入 `failed`，部分结果仍保留。采集脚本复用返回的 K 线计算技术指标，并按股票所属市场查询大盘状态；六个市场均按标的市场查询大盘状态；非 A 股板块榜单不可用，板块热点明确返回 false。

同一次自选股分析会共享报价、日 K 线和按市场获取的大盘状态（包含可选市场复盘）；风险与异动分析复用本次快照，资金流汇总和明细仍分开采集。采集任务使用共享的 6 线程 CLI 池，每支股票完成后即可接续异动分析，最终顺序保持调用方顺序。报价不跨调用保存。独立仓位/风控/筛选采集步骤并行执行。 两融历史明细按交易所/日期复用完整表，当日表和空表不缓存；CN 交易日历完整快照缓存一天。搜索按原优先级降级，单次查询的切换预算为 45 秒，综合搜索共用 90 秒预算；各请求使用剩余预算内的超时，严格总时限仍由宿主控制。同次综合搜索会跳过已确认不可用的引擎，下次独立调用重试。

信号记录支持同一存储文件的多进程读写；评估期间新增的信号会保留。价格必须为正的有限数值，持有期限为正整数，日期格式为 YYYY-MM-DD。存储文件含损坏 JSON 行或无效信号时，记录、评估和汇总返回错误，原文件保持原样。

信号评估仅在历史 K 线覆盖记录日时结算，缺少历史窗口则返回 `skipped_no_data` 并保持未结算。风险筛查返回 `data_complete` 和 `warnings`；数据不足时评级可为 `unknown`，`risk_score`、`veto_buy` 可为 null。告警的 `evaluated` 条目含 `error` 时表示无法检查，不能将未触发理解为已通过检查。

选股的 `filters_applied` 只列实际执行的条件，显式条件缺少数据时报错。A 股腾讯备用快照跳过市值缺失或非有限的标的，按供应商返回的原始行向后翻页；只有已知市值低于下限才提前结束，到达扫描上限有截断提示；接口报错或分页在已知总数之前终止时，不把已扫描的部分返回为完整结果。回测的 `period` 是实际数据期间，`requested_period` 保留请求期间，`warnings` 提示覆盖差异；买入预算包含佣金，年化收益和回撤按实际数据及初始资金计算。

## 无状态研究与风险计算

这些工具不保存自选股、账户或分析历史，也不提供调度/通知。现有数据工具采集行情和财务，宿主传入本次持仓、正文或快照；[完整输入约定与解读工作流](../skills/stock-analysis/references/stateless-analysis.md)供四个宿主共用。

大输入经权限受限的临时 JSON 文件传给 Python，调用结束后清理，避免 Windows 命令行长度限制；CLI 也支持 stdin 和 `--input` 文件。公告 HTML/PDF 可用 `extract_article` 从公网提取并检查 `truncated`；无文本层 PDF 的 OCR 仍不包含，只有标题或链接不能声称已读全文。

例如仓位预算（所有金额同币种，lot_size 由用户或交易规则确认）：

```json
{
  "equity": 100000, "cash": 20000,
  "entry_price": 100, "stop_price": 95,
  "risk_fraction": 0.01, "lot_size": 100,
  "fee_rate": 0.001, "slippage_rate": 0.001
}
```

将上述 JSON 保存为 `input.json` 后运行：

```bash
python tools/stateless_analysis.py position_size --input input.json
```

`dcf` 可加 `reverse=true` 和 current_price 求隐含营收增速，`disclosure` 可加 `financial_quality=true` 比较两期财务质量，`revisions` 可用 `mode=surprise` 比较有来源的公告前一致预期和首次披露实绩。三项均由调用方提供数据，省略新参数保留原输出。详见[输入、公式与限制](../skills/stock-analysis/references/stateless-analysis.md)。

上例对应宿主工具是 `calculate_position_size`。其余 CLI 子命令依次为 `peers/disclosure/portfolio/rebalance/dcf/event_study/robustness/snapshot/attribution/lookthrough/revisions/capacity/similarity/factor`；`dcf` 对应 `calculate_dcf_valuation`，只计算显式假设，不取数或估计 WACC。事件研究可直接传 `symbol/benchmark/start_date/end_date/event_dates`；回测验证可传 `symbols/start_date/end_date/strategies`，由 Python 复用行情接口，避免模型重新抄写历史 K 线。显式价格/datasets 模式仍支持离线计算，两种模式互斥。

组合归因、持仓穿透、盈利预期、容量、相似行情与因子分析的输入、覆盖和限制见[研究说明](../skills/stock-analysis/references/stateless-analysis.md#组合与量化研究)。

跨币种组合必须提供显式汇率；价格盈亏不含历史汇兑损益。组合压力测试是用户指定市场/行业/个股/汇率冲击的确定性 what-if，个股冲击覆盖行业、行业覆盖市场，汇率独立乘算，不是预测或最大亏损保证。调仓工具按目标权重和整手生成计划，先卖后买；现金不足时同比例缩减买单并以 `cash_limited/unfilled` 标记，计划数量不代表成交。稳健性工具（`validate_backtest`）仅支持 next_open、每窗口重新从现金开始，样本内敏感性不等于样本外表现；除滚动训练/验证（`folds`）与参数敏感性（`sensitivity`）外，还输出费用敏感性（`cost_sensitivity`，可选 `cost_multipliers`，默认 `[1.0, 1.5, 2.0]`）、自然年拆解（`yearly_breakdown`）、市场状态拆解（`regime_breakdown`）、可选基准归因（`benchmark_attribution`，通过 `benchmark` 或离线 `benchmark_bars` 提供）以及常见偏差检查（`bias_checks`，含样本外衰减、小样本交易数、参数切换稳定性、单年收益集中度、费用脆弱性、交易日断档与幸存者偏差提示）。

快照比较工具（`compare_analysis_snapshots`）除原始 `changes`（JSON Pointer）外，按优先级输出 `prioritized_changes` 与分桶摘要 `digest`（`thesis_changes`、`risks`、`first_triggered`、`evidence_gaps`、`other_changes` 及 `counts`）。支持可选 `rules` 条件列表识别首次满足条件；数据缺失或不可用归入 `evidence_gaps`，不视为风险或条件解除。

统一数据质量元数据（`data_quality`）在 `get_market_review`、`build_watchlist_context`、`validate_backtest`、`compare_analysis_snapshots` 中采用一致字段：`as_of`（实际数据日期，非采集时间）、`source`、`fallback_used`、`fallback_reason`、`missing`、`comparability`、`flags` 与 `limitations`。

## 命令预算

命令预算集中于 `tools/cli_budgets.json`：通用采集默认 120 秒、市场快照 240 秒、选股 top 须为正整数，预算按候选数及 6 个 worker 的批次计算（默认 20 个候选为 1830 秒）、13F 300 秒、名称解析与文本导入（首次拉取港美名录）360 秒；技术分析、市场状态、回测和风险筛查按实际嵌套调用另留预算；各宿主额外留 30 秒接收 CLI 输出。综合采集保留安全 JSON 错误及 error_code（timeout/empty_output/invalid_json/process_failed/tool_error），不会把失败当成有效空数据。

## 信号结算与评分口径

信号建议可沿用 source 标识策略版本，按来源复盘胜率、平均收益和样本量；未扣成本、未匹配基准的观察记录不能当作策略回测。

信号结算仅在价格口径可核实时进行：原始价格可直接比较；自动记录的默认 `record_date` 与 `price_date` 均按标的市场时区确定（显式 `date` 不变），并保存原始 `price_as_of`；`price_date` 晚于 `record_date` 时拒绝记录与结算；多头 target 必须高于 entry、stop 必须低于 entry，空头相反，否则拒绝记录。开盘先触 stop 按 open 结算，先触 target 按 target 保守结算，日内顺序未知的双触发仍 stop 优先；无止损的旧 HLC 记录可继续用 high/low/close 判定目标和到期，但若提供 open 也必须是正有限数值，有止损但缺 open 则拒绝结算。重复日期返回 skipped_no_data，复权乘除使用 Decimal。复权日线需该报价日的 adjustment_factor（复权价/原始价），当前日线 Tushare、Alpha Vantage 可提供。无 `adjustment_factor` 时，仅当全部 K 线同属 `qfq`/`total_return`、记录价严格落在锚点 K 线 `[low, high]` 区间内、且 `get_dividends` 绕过 24 小时缓存实时核验（`--no-cache`，`cache_bypassed=true`、`corporate_actions_complete=true`、`splits_checked=true`、`capital_gains_checked=true` 且行情源真实覆盖区间 `history_covered_from..history_current_through` 完整覆盖锚点日至评估末日）、无历史缺失/截断告警，且确认区间内无已实施或已公告的分红/拆合股/资本利得分配事件时，允许按 `factor=1.0` 结算并在 `evaluation_price_basis` 标注 `verification=no_corporate_action_verified`；A 股东方财富分红明细（`RPT_SHAREBONUS_DET`）不覆盖配股且不提供行情覆盖截止日，缺 `adjustment_factor` 时保持未验证；发生除权除息/拆股/资本利得分配、历史缺失告警、区间未完整覆盖、查询失败或口径未知时仍返回 `skipped_price_basis`，保持未结算，不猜测除权比例；记录日无 K 线时仅在前后因子一致（或已有明确报价日）时使用最近锚点，旧信号缺少报价时点且记录日因子变化时也保持未结算。换算后的 exit_price 是记录时价格单位的等价值，实际市场价可不同，evaluation_price_basis 保留依据。evaluate_signals 的 CLI 预算为 300 秒，内部提前结束采集并保存已完成结果，complete/deferred/warnings 指示需要重试的记录；预算耗尽后调整未结算记录的处理顺序，下轮优先处理尚未尝试的记录，避免慢请求长期阻塞后续信号。

市场复盘数据不足时温度/姿态为 null，信号 unknown，data_quality.limitations 说明限制。A 股市场宽度的 `trade_date` 来自东方财富或乐咕，日期不可识别时为 null；辅助行情请求失败只影响对应的数值或样本，不丢弃已知涨跌家数；`warnings` 指明哪些字段不可用，不把失败请求当作成功返回的空列表。复盘和选股仅合并与已确认交易日一致的宽度及指数；盘前和休市取上一已确认交易日。过期数据保留展示、不参与计分。仅有确认的宽度时按宽度计分；只有无日期指数可用时允许仅指数估算并标明时效未核实。无可用情绪分时，选股的乘数为 1.0。自选股异动采集失败时 anomaly_status=unavailable、anomaly_count=null，保留警告并计入 summary.partial，不能当成无异常。

L1 与 L2 综合分均在排序前按可用因子重新归一化；缺失或非有限因子不作零分处理，因子组内部也仅平均有效输入。factor_coverage.ratio 保留原始权重覆盖率，effective_weights 是实际归一化后的权重，高分仍需结合覆盖率判断。估值比较需同时读取 `pe_basis`；有限非正 PE/PB 的价值子分为 0，不能因数值更低而获得最高价值分。

L2 的 `vol20` 只使用恰好 20 个有效日收益，`factor_coverage.vol20_samples` 记录实际样本数，非正/非有限收盘价先剔除，空输入为 0；质量因子按 `report_date` 分组归一，避免年度累计与单季累计直接比较。资金流 5/10/20 日窗口不足返回 null，不按 0 或完整窗口处理。HK 快照统一带 `.HK`，US 快照移除东财交易所后缀并把类别股点号转为 Yahoo 连字符。主板 ST/*ST 按 5% 识别涨跌停，其他板块比例不变。

## 宏观流动性与分时承接

- `get_macro_anchors(group="liquidity_a"|"liquidity_hk")` 为可选分组。指标返回实际日期、来源、单位、窗口变化、滞后和缺失；现有默认分组维持原来的指标集合。方法及历史方向核验见[宏观流动性](../skills/stock-analysis/references/macro-liquidity.md)。
- `analyze_intraday_t0` 接受单日已收盘 A 股分钟 K 线及可选逐笔，`mode="backtest"` 使用按日期排列的历史会话。分钟输入、降级、配对条件和回放口径见[分时承接与底仓 T0](../skills/intraday-support-t0/SKILL.md)。
