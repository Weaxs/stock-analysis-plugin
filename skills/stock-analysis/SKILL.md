---
name: stock-analysis
description: 综合股票分析：联合技术、基本面、资金、消息和风险数据研判单只股票。用于多维分析、持仓处理或买卖计划；单一策略问题用对应策略 skill。
---

# 综合股票分析

## 先回答用户的问题

用户要求只返回 JSON 时，仅调用工具并输出一个合法的 JSON 对象，整个过程不插入进度文字、解释或 Markdown 围栏。

- 初次了解公司时，先解释主营业务和利润来源，再列近期变化、市场预期、最大不确定性和下一次可验证的事项。预期区分已披露指引、机构一致预期和估值反推。需要持续跟踪时，提供一条可确认的观察条件。
- 只问价格、财报指标或异动原因时，直接回答该问题，附来源、时间和关键缺口，跳过综合报告和交易计划。解释涨跌先核实行情及公告发布时间，再看同行、行业和资金。同步变化只是线索，缺乏直接证据时明确写「原因尚未证实」。用户指定 JSON 或报告时遵守所需格式。
- 「今天看什么」按 [自选变化](../watchlist-digest/SKILL.md) 整合事件和已确认的跟踪规则。「我看好它因为…」「原来的判断还成立吗」按 [投资逻辑复核](../thesis-review/SKILL.md) 建立草案或复核，无需用户提供技术字段。跨市场分列当地交易日、时区、币种和财报期间。只有同口径且汇率时点明确才比较折算金额。
- 综合报告将推断写入 core_conclusion.one_sentence，最关键的可验证事实写入 key_fact，明确哪些证据可能推翻判断并填 next_check。有同口径历史判断才填 change_since_last，注明比较日期。risk_warning 首项写最强反证或风险，data_quality.limitations 首项写最大缺口及它阻止了什么判断。直接写缺什么、因此无法判断什么，避免用“只返回了…”概括部分字段。保留标的、来源和数据时间。
- 没有可验证的依据时省略 time_sensitivity 和数值仓位。区分新增资金和已有持仓，观望不能推导出目标仓位为零。评分须解释依据，不能把中性分当作真实信号。区分请求参数和实际结果，文件名不能作为数据来源，未执行的筛查不推断维度、标记或结果。

批量研究、子任务分工、网页原文补证或报告文件交付时，必须读取[宿主研究与报告交付](references/host-workflows.md)。需要渲染报告时，最终回复用 renderer 的 `final=true`；仍需保存附件、发送或继续分析时保持默认 false。

在启用原生工具发现的 Pi 中，所需工具尚未暴露时，先用 `tool_search` 搜索确切工具名或英文关键词，再按本文流程调用；其搜索器目前不对中文分词。旧 Pi 或其他宿主按当前实际提供的工具直接执行。

在 dsh 提供 `stock_tool_search` 且所需工具尚未暴露时，先搜索中文功能关键词或确切工具名，加载后按原名调用；搜索不执行分析。没有发现入口时直接使用当前提供的工具。

美股机构研究调用 `get_us_holdings(cik, mode=auto)`：有当前或已检索历史 13F 时返回机构组合，否则按发行人 CIK 反查机构；也可显式选 `manager/issuer`，如 Berkshire `0001067983` 查组合、Apple `0000320193` 用 `issuer` 查机构。发行人映射仅使用核对 CIK 的官方 13D/G CUSIP，不做名称猜测；无映射直接报缺失。首次下载约 100 MB，后续缓存，共享 CLI 查询预算 300 秒（宿主另留退出余量）。读取 `report_date/filing_window_end/cusip_evidence`，区分持仓日期与披露窗口；修订重述替换、新增补充，缺基础版或未知修订时总量 null，并计入 `unresolved_manager_count`。`mapping_complete=false` 表示不能保证涵盖所有类别或变更，`complete_for_mapped_cusips` 只表示已映射证券在公开数据窗口的申报链完整性，不能称实时全部股东。期权/本金在 `positions` 单列，不能把跨机构持股简单合计成去重比例。机构组合查询仍返回最新已知报告期的原始 13F 与修订链接，缺少对应原始版时明确报错；`history_truncated=true` 时不能将旧记录当作已完整检索。存在修订先读原文，不能自动推断变化。

美股内部人研究调用 `get_insider_trades(symbol, days=90, top=10)`，需设置含真实联系邮箱的 `SEC_USER_AGENT`。`days` 按申报日期过滤，`top` 限制文件数；只将代码 P/S 视作买卖信号，授予、行权、赠与等保留原始代码和脚注，衍生品单列。Form 4/A 与原申报勿重复计算，检查截断和失败提示。`screen_risk` 已覆盖 A 股、港股和美股（A 股查限售解禁与中文线索，港股查 HKEXnews 风险公告与双语线索，美股查英文线索及 `SEC_USER_AGENT` 就绪时的 Form 4 内部人卖出）；日/韩/台不支持。

## 无状态分析扩展

当用户要求同行比较、组合风险/压力测试、目标权重调仓、仓位预算、DCF 估值（反推隐含营收增速加 `reverse=true`）或新旧分析比较时，MUST 读取[无状态研究工具](references/stateless-analysis.md)，分别使用 compare_stocks、analyze_portfolio_risk、plan_portfolio_rebalance、calculate_position_size、calculate_dcf_valuation、compare_analysis_snapshots。所有用户状态均由本次输入提供；调仓计划数量不等于成交，现金不足或整手差额必须读取 unfilled 说明。

产业链研究用 `analyze_disclosure_changes` 的 supply_chain，A/H 或 ADR 历史溢价用 `compare_stocks` 的 listing_premium。先读[证据、单位和时间对齐规则](references/stateless-analysis.md#产业链敞口与成本传导)。

核对股东回报与稀释、偿债缺口用 `analyze_disclosure_changes`，复盘买卖决策、测算月度税后股息用 `attribute_portfolio_return`。先读[输入与口径](references/stateless-analysis.md#股本偿债交易与股息复盘)，核对原始证据与假设。

组合收益归因、持仓穿透、盈利预期变化或财报预期差（`mode=surprise`）、交易容量、相似行情和因子有效性分别用 `attribute_portfolio_return`、`analyze_portfolio_lookthrough`、`analyze_earnings_revisions`、`estimate_strategy_capacity`、`find_similar_periods` 和 `evaluate_factor`。先查[输入和解释边界](references/stateless-analysis.md)。持续跟踪请让宿主调用 watchlist-digest、thesis-review、event-agenda 或 paper-trading。

## 意图路由表

快速问答先判断意图，按下表走最短调用链；完整综合研判走下方执行流程（gather 采集管线），不受此表限制。单工具可答的问题按各工具描述中的适用场景选择，本表不再重复。

用户要求分时承接、底仓做 T、VWAP 收复或逐笔主动方向时，转到 [intraday-support-t0](../intraday-support-t0/SKILL.md)。

用户要求短线、波段、交易计划或买卖时机时，读取[短线交易决策框架](references/short-term-trading.md)；普通基本面或长期价值分析不加载该参考。

用户询问非对称风险、赔率、盈亏比、凸性或脆弱性时，读取[肥尾、非对称风险与趋势收益诊断](../bull-trend/references/fat-tails.md)的非对称风险公式模板。

| 意图 | 调用序列 |
|------|---------|
| 个股买卖时机 | `get_technical_analysis` → `get_market_capabilities` → 当前市场支持的资金/风险工具 → `detect_market_regime`。A股可加 `get_capital_flow`(summary) 和 `screen_risk`；港股和美股也可调用 `screen_risk`（需披露 `data_complete`/warnings 与 `SEC_USER_AGENT` 覆盖边界），其他市场不得用缺失的资金或风险数据。veto_buy=true 则不入场；大盘下跌时个股看多信号降级为轻仓试错或等待；HOLD/WAIT 给出可观察触发条件 |
| 个股状态速览 | `get_quote` + `get_technical_analysis` |
| 场外公募基金净值 | `get_fund_quote`（6 位基金代码，如 018147） |
| 异动归因 | `detect_anomaly` + `get_news` |
| 大盘择时 | `detect_market_regime`；可补充 `get_market_stats(market)` 看涨跌家数，美股行业强弱用 `get_sector_rankings(market=US)`（ETF 代理） |

## 执行流程

### 第一步：采集数据

运行数据采集脚本（并行采集行情、K 线、财务、资金、筹码、新闻、舆情、风险和大盘状态；技术指标复用本次 K 线计算）：

```bash
python3 scripts/gather.py <symbol>
```

解析返回的 JSON 数据。如果某个字段为 `null` 或包含 `error`，表示该数据不可用，基于可用数据继续分析。大盘状态按股票所属市场查询，A/HK/US/JP/KR/TW 均使用各自指数；非 A 股板块热点不可用时 sector_heat=false，不能套用 A 股状态或把 false 解读成无热点。

解读实时行情前先调 `get_trading_phase` 确认该市场当前盘中阶段（盘前/早盘/午间休市/午盘/交易中/盘后/休市），避免把休市时的静态快照当作盘中信号解读。

场外公募基金净值查询使用 `get_fund_quote(symbol="018147")`，不要当作股票实时报价。`nav` 是 `nav_date` 对应的已披露日终净值而非实时价；`accumulated_nav` 为累计净值，`change_pct` 为日涨跌幅。`estimated_nav` 目前恒为 `null`，缺失时不得编造或当作实时成交价；QDII 净值可能滞后 1-2 交易日，须披露实际 `nav_date`。`TIAAxxxxxx` 使用 `get_quote` 获取投顾组合识别与无统一净值提示，不推算组合净值。`advisor_code/advisor_org` 按 TIAA 前三位机构段与资本市场标准网基金投顾业务编码表进行 best-effort 映射，来源和抓取时间随结果返回；投顾机构不等于主理人，查不到时保留 null。`official_disclosures` 目前仅对确认属于有知有行的 `TIAA001001/TIAA001002/TIAA001004` 提供，其他 TIAA 组合不得套用该站文章；有搜索配置时可返回 `disclosure_status=search_partial` 和 `public_search_results`，其中每项均为 `verification=unverified_search_result`，只能作为待核实线索，否则为 `unsupported_provider`。官方披露含发布日期、摘要、正文摘录和 URL；`disclosures_partial=true` 时必须视为不完整历史披露，不能当作实时业绩或完整成分基金清单。示例账户收益不等于用户收益，引用基金代码时必须保留对应文章日期和链接。

港股 `get_quote` 自动按 yfinance → 腾讯 → finnhub → longbridge 容灾，腾讯无需 API key，使用 `r_hk` 实时报价通道（`hk` 通道延迟约 15 分钟）。腾讯港股成交量为股，成交额及市值为港元；PB、换手率、量比为 null 时按缺失处理。腾讯也是港股 `get_kline` 的第二个源，以及美股报价和 K 线在 finnhub / longbridge 之后、alphavantage 之前的备用源。港美个股 K 线在腾讯为前复权（`adjusted="qfq"`），在 yfinance 为全收益口径（`adjusted="total_return"`）。

### 第二步：综合研判

根据获取的数据进行多维度分析：

**市场环境**：
- 当前市场处于什么阶段（上涨/下跌/震荡/高波动）
- 该阶段下哪些策略更适合，哪些应回避

**宏观流动性与估值敏感性**：

- 综合研判发现利率／外部融资敏感标的时，自动按市场调用 `get_macro_anchors(group="liquidity_a"|"liquidity_hk", days=30)`。恒生医疗、生物科技、创新药及以远期现金流为主的港股成长资产必须覆盖。对 A 股按利率敏感性、杠杆／再融资需求和信用环境决定是否纳入，举证依据是现金流及融资结构。
- 按[宏观流动性分析口径](references/macro-liquidity.md)解读并填写报告的 `macro_liquidity`。利率与汇率记录实际日期、来源和窗口变化，估值传导和行业基本面各写一段。

**技术面**：
- 趋势判断：均线排列、MACD方向、布林带位置
- 买卖信号：金叉/死叉、超买/超卖、支撑/压力位
- 成交量：量价配合、放量/缩量

**基本面**：
- 估值水平：PE/PB 相对行业和历史分位
- 盈利能力：ROE、净利润率
- 财务健康：负债率、流动比率仅作初筛。分析财报、偿债能力或再融资风险时，须读取 [Mehrling 多主体资产负债表与支付时间表](references/mehrling.md)，沿主要债权债务说明谁欠谁、何时付款、延付会影响谁，分别判断账面净资产和到期支付能力。把资金缺口、融资依赖或证据不足写入现有 `risk_warning`。

**资金面**（A股，必须走 `get_capital_flow(mode=summary)`，不要另起口径）：
- 资金面评分用返回的 `fund_flow_score`（0-100）与 `fund_flow_score_label`，并写出 `fund_flow_score_components` 的 raw/base/adjust；`flow_source` 标明数据来自 eastmoney 还是 efinance 降级
- 主力净额读 `main_net_5d/10d/20d`（主力=超大单+大单），散户净额读 `retail_net_5d/10d/20d`（中单+小单）；两者必须成对引用
- 恒等关系必须交代：任一交易日 主力+中单+小单 ≡ 0，所以散户净额恒为主力净额的相反数。**「主力/散户背离度」不是独立信号**，只能说明对手盘规模与筹码转移方向（`divergence.main_vs_retail_20d.direction` 为「主力流出/散户接盘」即派发）
- 真正有信息量的背离看两处：`divergence.main_vs_price`（价涨主力卖=派发、价跌主力买=吸筹）与 `divergence.short_vs_long`（5日与20日主力方向分歧）
- 评分口径：`raw = 0.5*主力净占比均值(5日) + 0.3*(10日) + 0.2*(20日)`，`base = 50 + 5*raw`，调整（短中期分歧 -5、价涨主力卖 -5、价跌主力买 +5），裁剪 0~100。`fund_flow_validation=not_validated`，是启发式排序，不得单独构成买卖依据
- 5/10/20 日窗口未齐备时 `fund_flow_score_label=insufficient_sample`，评分按缺失处理，不得用剩余窗口重新分配权重凑分

**消息面**：
- 近期重要新闻和公告
- 可能影响股价的事件

**风险筛查**：
- 只列本次 screen_risk 实际返回的风险项；未运行时省略整个风险筛查对象，不能声称检查过任何维度。
- 风险评级（low/medium/high/unknown）和一票否决（veto_buy）；查看 data_complete、warnings，unknown 或 null 表示缺少数据，不能据此判定低风险或已通过检查
- 如果 veto_buy=true，必须在报告中醒目提示

### 第三步：渲染研报

1. 按 [报告 schema](../../schemas/report_schema.json) 构建结构化报告。
2. 每个结论只使用成功返回的数据；缺失维度在 `risk_warning` 中说明影响。必须填写 `evidence`，每项使用原始工具结果路径（如 `get_quote.price`）、读者可理解的 `label`、原始 `value`、实际 `source` 和数据时间 `as_of`；未知来源或时间填 null，不用采集时间替代。历史财报与顶层快照分别引用日期、币种和单位，不把不同期间的数值拼成同一结论。 来源与时间沿证据 path 继承最近父对象的 source（该键缺失时用 snapshot_source）和 data_as_of，子对象的对应值（包括显式 null）覆盖祖先；数组项及 warnings 字符串同样继承，不能仅因叶子字段没有来源就填 null。整条路径均未提供对应元数据时才填 null，不能用工具名或策略方法名代替来源；as_of 保留完整数据时间及其时区。report_date 是财报报告期，应单独引用 value，不能当成披露日期或 data_as_of。证据 path 不含调用参数，例如 get_financials.periods.0.roe；股票名称未返回时 stock_name 填“未知”，不能凭常识补名；已知返回对象中未提供的末级字段可用 value=null 表示未知，其 source/as_of 可填 null，若填写则必须来自已知父对象；不能编成空数组、字符串或数值，不能跨缺失对象或数组编造路径；错误 value 保留原始字符串，不加 error: 前缀。请求的期间或文件路径不证明实际数据覆盖期或文件内容，需与实际返回数据区分。
   逐项对照 evidence 复核结论、风险、data_quality.limitations 和交易计划中的来源与时点。仅对同一指标、同一期间、同一口径且来源明确的多份证据比较异同。evidence 中的 null 是未知占位，不能当作一个来源。比如报价有来源而回测缺少来源时，正文只写“回测来源未知，无法交叉验证”，不判断同源、异源、来源数量或有无冲突。任一时间未知时不称同步。未返回的设置只能写“未知”，例如未披露滑点和费用时，不能写成“未模拟滑点与费用”。
   说明证据缺口时，先写已有事实，再指出缺少什么、影响哪个判断。单次报价不足以判断趋势，少量盈利交易不足以支持方向性决策，均不能概括为“没有证据”。结论、评分理由与风险提示须一致。区分业务指标与代码、来源、时间等元数据，使用“仅有”“唯一”前核对全部返回字段。
   区分工具返回的事实、方法定义和分析推断。可依据工具说明解释模拟假设，例如 `next_open` 默认按前日收盘信号、次日开盘价模拟成交；这不保证实际成交。逐项说明回测的执行限制。若只知道未模拟排队优先级，说明实际成交可能不同；缺少成交、滑点和成本证据时，不判断收益偏高或偏低。
   同时填写 `data_quality.flags/limitations`：关键数据缺失用 `partial_data`，明确过期行情用 `stale_quote`，同期间同口径来源冲突用 `conflicting_data`，回测/信号样本不足用 `insufficient_sample`。出现这些限制时降低置信度，不能给出 strong_buy；没有有效现价时不编造数值交易计划。数据完整时 flags 为空数组，限制仍按实际模拟条件说明。
3. 提交前逐项核对 `evidence.path`。使用 `gather.py` 时，将实际返回的 `quote.*`、`financials.*` 分别映射为 `get_quote.*`、`get_financials.*`，按同一清单核对。未通过直接调用或批量采集取得的工具对象不列路径，也不填 null 占位。以下字段只要本次工具已返回，就必须各有独立的 path/value 项：
   - 行情：`get_quote.price`、`get_quote.data_as_of`。
   - 财务：`get_financials.report_date`、`get_financials.roe`，以及历史 `periods` 中实际返回的 `report_date`、`roe`，路径含数字下标。
   - 回测：`run_backtest.metrics.total_trades`、`run_backtest.metrics.win_rate`。按“本次回测共 N 笔卖出交易”写入 key_fact，禁止缩写为“N 笔回测”。其他段落只说明样本对判断的影响，不重复计数。若 `total_trades=0`，证据保留 `win_rate=0` 原值，正文写“无卖出交易，胜率不可用”。有卖出交易时，胜率反映盈利交易占比。另行核对组合总收益率，避免把其中一项称作唯一证据。
   每项保留原始 value，并按第 2 项填写 source/as_of；正文中的数字及其他证据的 as_of 元数据不替代独立引用。漏项先补齐再提交。
   全文（含风险和持仓建议）沿用证据口径。按字段核对返回值和工具定义。回测的 `total_trades/winning_trades` 单位为笔，`win_rate/total_return` 为小数比例。报价币种未知只限制对该报价的解释。仅对确实无法确定单位的字段写“原值（单位未知）”，不能按市场补“元”或“%”。data_as_of 只表示报价时点，未经明确标注用“报价”，不能据时间推定收盘价或实时成交。单个 report_date 只说明本次返回的报告期，未经核实不称最新披露。
   报价过期时，历史价格仅在 evidence 列示；结论与风险说明均以报价的 data_as_of 为行情覆盖截止点，明确该时点至分析日及之后的行情变动未知，等待新报价后再制定当前数值交易计划。
4. 调用 `render_stock_report`：快速问答用 `brief`，完整研判用 `full`。
5. 输出渲染后的 Markdown；只在用户要求机器可读数据时附加结构化 JSON。

## 信号跟踪闭环

- 给出明确买卖建议（方向 + 入场价/目标价/止损价）时，调 `record_signal` 存档，`source` 填触发该建议的 skill 名（如 `stock-analysis`、`dragon-head`）。
- 后续会话用 `evaluate_signals` 结算到期信号（target_hit/stop_hit/timeout 并回写收益），用 `get_signal_summary` 复盘胜率与平均收益（可按 source/symbol/status 过滤），同时报告 `return_samples/sample_warning`，缺失收益不按零计；这些是观察性建议记录，不是扣除成本的策略回测。
- 信号持久化在本地 JSONL（`$STOCK_SIGNAL_STORE` 或 `~/.stock-analysis/signals.jsonl`）；是否记录由宿主 Agent 决定，不阻塞报告输出。

## 注意事项
- `get_kline` 的 `count` 必须是正整数，默认 60。A 股股票/ETF 数据为前复权，每条记录 `adjusted="qfq"`。显式 A 股指数（`sh000xxx` / `sz399xxx`）、yfinance 返回的目录内价格指数（如 `^HSI`）和腾讯返回的 `^HSTECH` 均为原始点位，`adjusted="none"`。复权数据源全部失败时说明数据缺失，不用未复权价格补算指标或信号。
- `get_quote` 的 PE 必须连同 `pe_basis` 解读；dynamic、trailing 与 unknown 不是同一口径，不能直接比较。
- `get_financials` 的 Yahoo 顶层快照按 `snapshot_units` 解读：`roe/profit_margin/dividend_yield=ratio`，`debt_to_equity=percent`，例如 150 表示 150%，不是 150 倍。
- `detect_market_regime` 用 `index.as_of` 核对实际日期并披露 `warnings`；`above_ma60=null` 表示历史不足，不能当作高于或低于 MA60。
- `get_technical_analysis` 的 RSI 全涨窗口为 100、全平为 50；预热不足的 RSI/量比不得解释为中性。量比是当根成交量除以前 5 根均量，不包含当根本身；不足时返回 unavailable/insufficient_data，不称为正常量价。
- 行情读取 `source/fetched_at/data_as_of`，`fetched_at` 是 UTC 采集时间；`as_of_basis=trading_calendar` 是日历推断，不能声称是提供方报价时间。提供方时间未知时明确说明时效性未核实。
- 始终提供风险提示
- 不做绝对化的涨跌预测
- 建议用户结合自身风险偏好做决策
- 如果某些数据获取失败，说明情况并基于可用数据分析
- 如果风险筛查返回 veto_buy=true，必须醒目标注并建议谨慎

完成标准：每个买卖建议都对应可观察的触发条件和失效条件，且所有缺失数据及其影响已说明。

## 低频价投数据

按用户问题选择数据，完整说明口径、采样覆盖和缺失项：

- 判断估值贵贱：`get_valuation_history(symbol, years=5)` 的 PE-TTM/PB 历史正值分位与 Band；亏损 PE 不计算分位，实际采样不足五年必须说明；美股为 SEC 申报派生的周采样，读取 `share_basis/warnings`。
- 查市场一致预期、机构覆盖或 EPS 修正用 `get_financials(symbol, include_consensus=true)`。A 股和美股历史预期传 `consensus_as_of="YYYY-MM-DD"`。读取[预期比较口径](references/stateless-analysis.md)，区分预测、实绩和采集时间。
- 读多年财报：`get_financials(symbol, periods=10, annual=true)`；A 股按年报筛选，港股按源实际可得年度数返回。财报期不等于公告日，年报历史不能用于假定当时已知信息的回测。
- 财报季排期：`get_earnings_calendar(report_date="YYYY-MM-DD", symbol=...)`，区分最新预约日期、实际披露日期和已公告业绩预告，不把预告当业绩实绩。
- 股东变化：`get_shareholder_structure`。A 股北向值是财报十大流通股东中的 HKSCC 名义持股，缺席不等于零，不能当成日度北向买卖；港股南向值按港交所披露日期使用。
- 大盘估值：`get_index_valuation(symbol="000300", years=5)`；中证近期 PE1 不冒充 PE-TTM、PB 或多年分位。
- 信用风险偏好：`get_cds_index` 返回市场级 CDS 指数的窗口变化与分位，只作行业/大盘背景；不是个股 CDS，不能单独推出个股方向。按标的只取一个最贴近的指数和期限（如 `index="民企", tenor="1Y"`），不要无过滤拉全部：A 股民营企业用民企，央国企/高评级用高等级，科创板/硬科技用科创，长三角企业用长三角，新能源/环保用碳中和；美股投资级公司用 `source="global", index="CDX.NA.IG"`，高收益/高杠杆用 `CDX.NA.HY`（价格，下跌表示信用走弱），欧洲公司用 `ITRAXX EUROPE` 或 `CROSSOVER`。对应关系是代理，报告时说明。
- ETF：`get_etf_details(symbol="510300", benchmark="sh000300")`。折溢价须看净值/行情日期；披露持仓不是完整实时申赎篮子，指数成分与基金持仓分别呈现。跟踪误差必须给出用户认可的基准。
- 股息：`get_dividends` 区分历史、未来除息日历（upcoming 包含当日事件，只有数据源提供派息日时才保留除息后待派息记录。A 股当前只有除息日，须另查公告核实派息日）和排行；history/calendar 支持 A/HK/US/JP/KR/TW，排行仍仅 A/HK。预案不计入已实现 TTM 股息。名义每股现金未重算送转股口径，遇送转股时不得据此精确比较持有收益。
- 两融：`get_margin_trading(include_ratio=true)` 的 `margin_buy_ratio_pct` 只使用同日成交额；null 表示不可计算。

慢变数据存于 `~/.stock-analysis/cache`：财报、基本信息及新历史数据按天，板块映射按周；行情仍实时查询。输出中的报告期/数据日期决定能否用于判断，缓存命中不代表数据已更新。

### 补充数据覆盖

get_shareholder_structure 的 northbound 优先使用沪深官方季度总量；northbound_nominee 只是十大股东推断，不能混同。get_etf_details 的 basket 是完整已发布 PCF，对价数量/现金替代规则不是基金实际持仓或NAV权重。HK 股息排行使用 get_dividends(mode=ranking, market=HK)，年度口径不能称 TTM。

实际披露股票持仓可用 get_etf_details(include_full_holdings=true) 获取半年度/年度表；按 as_of 解释，数量为股、市值为人民币元。默认不取大量明细；不是实时全资产组合，不与 PCF 对价数量混同。

信号价格使用原始报价口径，自动记录的默认 `record_date` 与 `price_date` 均按标的市场时区确定（显式 `date` 不变），并保存原始 `price_as_of`；`price_date` 晚于 `record_date` 时拒绝记录与结算。多头 target 必须高于 entry、stop 必须低于 entry，空头相反，否则拒绝记录。开盘先触 stop 按 open 结算，先触 target 按 target 保守结算；日内顺序未知的双触发仍 stop 优先。复权 K 线需有该报价日的可核实 adjustment_factor，才能换算入场/目标/止损及收益；缺失时 skipped_price_basis 并保持未结算，不得猜测拆股或除权比例，重复日期、最高价低于最低价或开收盘价超出高低区间时返回 skipped_no_data。记录日无 K 线时仅在前后因子一致（或已有明确报价日）时使用最近锚点；旧信号缺少报价时点且记录日因子发生变化时必须保持未结算。到期持平（timeout_flat）计入已结算总数，不计为盈利或亏损。evaluate_signals 返回 complete/deferred/warnings；预算耗尽时已完成结果保存，未处理记录下次重试。当前仅日线 Tushare、Alpha Vantage 提供可验证换算系数，其余复权来源可能跳过结算。

用户说“我的自选股”且未提供代码时，先调用 get_watchlist 读取当前自选股列表（Pi 默认用 Roam 列表，其他宿主默认用 dsh 列表），再把 symbols 传给 run_watchlist_analysis 或 build_watchlist_context；空列表要如实说明，不自行补股票池。

自选股上下文异动检查失败时 anomaly_status=unavailable、anomaly_count=null，并提供 anomaly_error/warnings；summary.partial 不得写成无异常或完整成功。
