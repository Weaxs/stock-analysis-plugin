# 无状态研究工具

这些工具在一次调用中计算，不维护自选股、账户、规则或历史。宿主/用户显式提供本次持仓、历史快照与正文。采集继续用已有行情、财务、公告工具。MUST 从原始结果取值、保留来源和时点；MUST NOT 补造缺失值、股票池或持仓。缺少必需输入时只索取该输入。

## 同行比较：compare_stocks

1. 确定用户提供或有明确行业依据的可比股票，调用 get_financials/get_quote/get_stock_info；必要时 resolve_stock_sectors。不要用全市场估值直接代替同行。
2. 传 `companies`（2..30项），每项 `{symbol, period, metrics}`。`metrics` 每项 `{name, value, unit, basis, source?}`，缺失 value=null。`period` 是指标的共同报告期或估值日；同一公司不同期间的指标应分批比较。
3. 核实单位。A 股 roe/net_profit_margin/gross_margin 可能是百分数，而 Yahoo roe/profit_margin 是小数；只有确定源口径时才换算并记录依据。金额单位必须含币种。不同年度、TTM 与单季、合并与母公司报表分开。
4. 工具只有 unit/basis/period 完全一致且至少两项有效数值时返回 ascending。它表示升序，MUST NOT 称为买入排名。亏损 PE、负 PB 和行业特有口径需另行说明，不按“越低越好”解释。

## 产业链敞口与成本传导

用 get_announcements、extract_article 追溯年报的分部收入、成本构成和主要客户供应商，必要时核对对方披露。每条关系注明报告期、原文、页码或网址。区分实名交易方、匿名客户、材料类别和推测关系。主题关联只能作为线索，不得反推客户身份。未知金额单独列为证据缺口，不能填零。

调用 `analyze_disclosure_changes(supply_chain=...)`。传 symbol、period、currency、revenue、cost 和 links。收入、营业成本和各项金额使用同一期间、业务范围、币种和单位。每行含 party、direction、source、evidence、amount。上游 upstream 以计入营业成本的金额除以营业成本，不能直接套用采购额。下游 downstream 以销售额除以收入。各行可能重叠，不得简单求和。

上游可同时传 shock 和 pass_through。例如材料成本 200，涨价 20%，转嫁 25%，则增量成本 40，提价收回 10，毛利减少 30。分别按无法转嫁、部分转嫁和完全转嫁复算，说明假设、合同调价周期、库存和套保影响。模型假定销量不变，结果仅表示毛利变化。

## A/H 与 ADR 比价

调用 `compare_stocks(listing_premium=...)`。先核对发行人、股份类别、存托协议、换股生效日和两地报价币种。source 注明两地报价、汇率及比例来源。只用同一股本口径的未复权成交价。get_kline 返回的复权价须有可靠 adjustment_factor 才能还原，不能直接代替原价。

- symbol 和 currency 是主报价及其币种，reference 和 reference_currency 为参考报价及其币种。prices 每行给 at、price、ratio（当时每一主报价单位代表的参考股数）。例如一份 ADR 对应 8 股普通股，ratio 填 8。reference_prices 每行给 at、price，fx 每行给 at、rate（每单位参考币折合主报价币金额）。
- 三组各 1 至 5000 条。at 为实际可用时刻，含时区，例如 2026-03-20T16:00:00+08:00。不得把同一天晚收盘的价格提前使用。按主报价时刻向前匹配参考价和汇率，max_age_hours 为两者最大允许时差（0 至 168 小时）。跨拆股、换股或长假须检查有效期，不能跨口径错配。
- 溢价 = 主价 ÷（参考价 × 汇率 × ratio）− 1。history 保留各自时点，excluded 列出无法配对的主价时点。报告样本数、窗口、中位数、极值及最新分位。percentile 为不高于最新溢价的样本占比（0 至 100）。最新点失配时 current 和 percentile 为空。提示非同步交易、流动性及转换限制，不把价差当作可成交套利收益。

## 公告财报比较：analyze_disclosure_changes

财务质量检查时传 `financial_quality=true`。先核实前后为同一企业相邻且等长的可比期间，每项 metric 的 unit 写明币种和金额单位，basis 统一标明期间类型、会计口径和合并范围。保留原始 source，缺失或口径不符的指标返回 null。使用以下指标名：

- `cash_conversion` = operating_cash_flow / net_income，仅净利润为正时计算。
- `accruals_to_avg_assets` = (net_income − operating_cash_flow) / 两期 total_assets 均值。使用合并净利润，避免混用归母口径。
- `receivables_growth_minus_revenue_pp` = accounts_receivable 增速减 revenue 增速，单位为百分点，两项基期均需为正。结合账期和季节性解释。
- `cash_to_debt_due_12m` = unrestricted_cash / debt_due_12m，分母为未来十二个月到期的有息债务本金，须为正。不可拿货币资金和总债务代填。结合 [支付时间表](mehrling.md) 核对期内缺口。以上比值均为小数，指标异常只提示进一步核查。
- 扩展多期异常联查可传 `periods`（2..20期 `{period,metrics}`，从早到晚，标签统一用 2024、FY2024、2024Q1 或 YYYY-MM-DD 格式）和 `industry`（如 `bank/insurance/financial/real_estate/software/general`），补充计算 `inventory_growth_minus_revenue_pp`、`rd_capitalization_ratio`、`capex_to_depreciation`、`non_recurring_to_net_income`，并输出 `flags` 与 `applicability` 适用性边界（金融/轻资产等豁免项不机械打分）。

传 `previous/current`，每项 `{text, source, period, metrics}`；正文上限200000字符，metrics 形状同上（可为空），`max_changes` 默认30、上限100。

先查询原始公告；HTML/PDF 可用 extract_article，默认3000字符。用于披露比较时按所需正文设置 max_chars（上限200000）并检查 truncated；truncated=true 不能当作全文。无文本层的 PDF 仍需宿主 OCR 或用户提供，MUST NOT 把标题、链接或搜索摘要冒充全文。缺少正文时仍可分析已核实的财务指标，但不要调用要求正文的比较工具。

工具输出精确到传入文本行号的变化片段、来源、截断标志和指标差异。文本差异本身不等于经营变化；Agent 要阅读上下文，说明发生了什么、与原预期的关系和可能反证，并引用原文。金额单位和 basis 一致才计算 delta；前期值大于0才计算普通增长率，亏损转盈另述。报告期可不同，但必须核实是可比同长期间（年度/同比单季等），累计季度不能直接当单季。

## 组合风险与压力测试：analyze_portfolio_risk

输入 `base_currency`、基准币种 `cash>=0`、`positions`（1..100项）。持仓 `{symbol, quantity, price, currency, cost?, stop_price?, sector?, as_of?}`，现货多头；重复标的先汇总。价格/数量为正，单位由调用方确认。

可选 `fx_rates:[{currency,rate}]`，rate 表示一单位非基准币种兑换多少基准币种；基准币种隐含1，禁止重复。缺汇率不能部分汇总冒充总资产。相同币种现金先换成基准币种再输入；其他币种现金可按现金类头寸单独注明，不能当股票计算相关性。

输出总权益、现金权重、单股权重、行业/币种敞口和持仓 HHI（不含现金项）。`price_pnl_base` 是按当前汇率折算的本币价格盈亏，MUST NOT 称为包含汇兑损益的账户真实收益；缺任何成本时为null。`stop_loss_risk_base` 是从现价到止损的损失情景，缺任何止损时为null，不保证成交。

可选 `histories:[{symbol,prices:[{date,close}]}]`，工具按每对标的共同日期计算收益相关性；至少4个共同价格点、存在波动才有结果。不是组合收益率或汇率调整后的相关性；少样本、跨时区非同步收盘和缺交易日都应说明，不从相关性推断因果。缺历史时明确相关性未计算。

可选 `stress_scenarios`（1..20项）执行确定性压力测试。每项包含唯一 `name`，以及可选 `market_shock`、`sector_shocks:[{sector,shock}]`、`symbol_shocks:[{symbol,shock}]`、`currency_shocks:[{currency,shock}]`；shock 是 -1..1 的小数。个股冲击覆盖行业冲击，行业冲击覆盖市场冲击；汇率冲击独立乘算，不能与资产冲击重复相加。基准币种不能相对自身冲击，重复或当前组合中不存在的标的/行业/币种会报错。

`stress_tests` 返回每个情景的 `equity_before/equity_after/pnl_base/return_pct` 和逐持仓 `asset_shock/fx_shock/value_before/value_after/pnl_base`。这些是用户指定冲击下的 what-if 结果，不是预测、VaR 或最大亏损保证。

存在至少 2 个带历史收盘的持仓且共同交易日充足时，自动输出 `risk_contribution`（组合日/年化波动率、各持仓边际风险贡献 `mrc_daily`、成分风险贡献 `component_risk_daily` 与占比 `risk_contribution_pct`）。现金按零收益计，未覆盖持仓不重新分配权重，结果只反映已覆盖部分。下跌样本须匹配收益区间两端。可选 `rolling_window`（5..252）计算 `rolling_correlations`，可选 `downside_threshold` / `benchmark_history` 计算下跌日相关性 `downside_correlations`，可选 `style_exposures` 汇总组合加权风格敞口 `style_exposure`。

## 目标权重调仓：plan_portfolio_rebalance

输入 `base_currency`、基准币种 `cash>=0`、当前 `positions`（0..100项，纯现金可为空）和 `targets`（1..100项），汇率格式同上。当前持仓字段与组合风险一致，cost/stop_price 可保留但不参与调仓。

每个 target 包含 `{symbol,weight,price?,currency?,sector?,as_of?,lot_size?}`。已有标的可继承当前价格、币种、行业和时点；新标的必须提供 price/currency。已有标的覆盖 price/currency 时，该有效价格与汇率同时用于初始权益、目标数量和调后权益，不能把新旧价差异计为无交易成本。weight 为 0..1，所有目标权重之和不得超过1，未分配部分保留现金；weight>0 时必须提供用户或交易规则确认的 lot_size。未出现在 targets 的当前持仓按 weight=0 全部退出。正目标权重按初始权益、参考价格和汇率向下取整到交易单位，不足一个交易单位则报错，不向上凑整。

可选 `fee_rate`、`slippage_rate`（每边0..0.1）和 `max_turnover_fraction`（非负，默认不限制）。换手按买卖参考金额合计/初始权益计算，全仓换仓可超过1。计划先卖后买；卖出按 price×(1-slippage)×(1-fee) 估算回收，买入按 price×(1+slippage)×(1+fee) 估算成本。现金不足时所有买单按同一比例缩减并向下取整到各自交易单位，`cash_limited=true`。

输出 `orders` 是参考价下的计划订单，不是已提交委托或成交；`unfilled` 分别用 `reason=lot_rounding/cash` 标记整手差额和现金未满足数量。整手差额按未取整原始调整需求减去整手后的计划数量计算，现金缩减另按计划前数量减去最终数量计算，两者不得重复。`positions_after` 同时保留 `target_weight` 与计划后的实际 `weight`，并返回 `cash_after/equity_after/gross_turnover_fraction/estimated_cost_base`。全额退出允许卖出当前全部数量；部分买卖向下取整，不为了贴近目标而超出目标。工具不提交订单，实际成交、未提供税费/最低收费、结算和流动性仍需核实。

## 仓位预算：calculate_position_size

必需 `equity,cash,entry_price,stop_price,risk_fraction,lot_size`。风险比例0..1，止损正且低于入场价，现金0..equity，交易单位正整数。所有金额同币种。

可选 `max_position_fraction=1`（0..1）、`fee_rate=0` 与 `slippage_rate=0`（每边比例0..0.1）。买入现金按 entry×(1+slippage)×(1+fee)，止损回收按 stop×(1-slippage)×(1-fee)；每股差额计入风险预算。现金、风险和本次最大买入资金分别向下取整到lot，取最小数量。已有同股持仓时，先扣减用户允许的新增仓位和风险额度，不能把本次额度当成最终账户仓位限制。

lot_size 来自用户或可核实交易规则，尤其港股不能统一猜100股。工具不覆盖券商最低收费、未提供税费、跳空和流动性风险。quantity=0 表示当前约束下不足一个交易单位，MUST NOT 向上凑整。

## DCF 估值：calculate_dcf_valuation

历史查询用 `get_financials(as_of="YYYY-MM-DD")`，与 DCF 输入互斥。附加预期默认沿用该日，可指定更早的 `consensus_as_of`。美股按 SEC 披露日还原，后续修订仅供核对。A/港股仅按可得披露日过滤，无法排除重述，无披露日则不返回快照。

A/港/美股可先调用 `get_financials(symbol, annual=true, periods=5, include_dcf_inputs=true)` 取年度收入、营业利润、税、现金流、资本开支、现金、债务、少数股东权益和股本。美股优先 SEC companyfacts，A 股和港股配置 `LIXINGER_TOKEN` 时优先理杏仁；主源缺失字段按同财年同币种用 Yahoo 补齐（租赁口径不同，不跨源补），并在 `field_sources` 标注。A 股 `operating_income` 是营业利润（含投资收益和公允价值变动），不等于 EBIT，用作经营利润率前需剔除。仍缺的字段列在 `missing_fields` 且为 null，MUST 向用户索取或另行核实，不能补默认值。`total_debt` 不含租赁；租赁负债在 `lease_liabilities`，是否计入 `debt` 由调用方明确。传给 `calculate_dcf_valuation` 时 `minority_interest` 对应 `minority_interests`，`total_debt`（加上选定的租赁）对应 `debt`。

必需 `currency,units,base_revenue,revenue_growth,operating_margin,tax_rate,sales_to_capital,wacc,terminal_growth,terminal_wacc,terminal_roic,diluted_shares`。逐年数组长度相同且为1..10年；比例均为小数。可选 `cash,debt,minority_interests,nonoperating_assets,other_claims,current_price`。所有金额和股数口径一致。

反向估值传 `reverse=true` 和同币种正数 `current_price`。保留原正向估值，另返回 `reverse_dcf`。固定预测年数、各年利润率、税率、资本效率、折现率及终值假设，求能解释现价的恒定年营收增速。growth_rates 为小数，范围沿用正向模型的 −99% 到 1000%。仅在 unique 时报告单一数值。multiple 列出所有通过回算的解，no_solution 表示区间内未找到可验证解，indeterminate 表示无法从价格识别增速。数值求根可能无法区分极接近的解。不得把隐含增速当作一致预期。

工具按达摩达兰 FCFF 口径计算：税后营业利润减去收入增量/销售资本比得到FCFF，终值再投资率为 `terminal_growth/terminal_roic`。输出企业价值、股权价值、每股价值、终值占比和 3x3 终值 WACC/增长敏感性。它不估计 WACC、ERP、国家风险、β或行业销售资本比，也不处理期权、租赁、金融企业和失败概率。结果是假设驱动估值，MUST NOT 当作买卖信号。

分部估值传 `mode="sotp"` 与 `segments`（1..30 项，支持 `ev_ebitda/ev_sales/pe/pb/explicit_ev/explicit_equity` 及 `ownership_pct`、`consolidated`、`is_nonoperating`），可选 `corporate_overhead` 与 `conglomerate_discount`。顶层 `cash/debt` 仅传母公司自身余额加 EV 分部按持股比例归属的金额，不含权益估值已反映的部分。例：持股 60% 的 EV 分部债务 40，只计入 24。若分部已按 `ownership_pct < 1` 扣减少数权益而顶层又传 `minority_interests > 0`，默认报错防止重复扣减（除非显式 `allow_additional_minority_deduction=true`），并输出 `double_counting_audit`。

## 事件研究：analyze_event_study

通常直接传 `symbol,benchmark,start_date,end_date,event_dates`，由共享 Python 核心取数，避免模型复述整段K线。股票与基准应属于同一市场（例如 `0700.HK` 与 `^HSI`），仅使用已识别的指数。核对 `warnings` 中的口径差异。代码模式输出实际覆盖区间和提供方复权标记，没有标记时明确未指定，不用调用方猜测覆盖。开始日期须覆盖事件前一交易日、结束日期须覆盖最长事件窗口。也可使用下面的显式价格模式，两种模式互斥。

传 `prices,benchmark_prices`（各2..20000条 `{date:"YYYY-MM-DD",close}`）、`event_dates`（1..100个唯一日期，或传结构化 `event_details`）、`price_basis`（明确股票与基准各自复权口径）。可选 `horizons`（1..20个 `-250..250` 整数，默认0/1/5/10/20；负数衡量截至事件前一日收盘的抢跑漂移）。`event_details` 支持 `release_session`（`after_close` 自动顺延至下一交易日）与 `surprise_bucket`（`beat/miss/inline/unknown`），汇总输出分位数及 `pead_summary`。复用 get_kline，先核实数据覆盖事件前一交易日至最大窗口结束。

事件日映射到股票序列中不早于指定日期的首日；使用纯 `event_dates` 时盘后事件应显式传下一交易日，使用 `event_details` 且 `release_session="after_close"` 时工具自动顺延至下一交易日。基点是该日前一个股票交易日收盘；horizon=0表示事件当日收盘，负 horizon 衡量截至该基点前的抢跑收益。基准必须同市场，并在两个端点都有数据，缺失时不移动事件日期。收益差是股票与基准各自买入持有收益的差（百分点），不等于因果影响。

MUST 核实完整交易日、复权、币种和股息处理。工具无法从缺行判断是停牌、节假日还是数据故障。重叠事件标识意味着样本不独立；完全没有有效超额收益样本（包括股票窗口不足或基准端点缺失）的事件不参与重叠计算，不应误标相邻有效事件；部分 horizon 无效时，重叠区间只覆盖有效 horizon。少样本均值不能作为稳定预测。

## 回测稳健性：validate_backtest

通常传 `symbols:[代码],start_date,end_date,strategies`，Python 直接复用现有 K 线获取；不要让模型抄写数千条行情。也可使用下面的显式 datasets 模式，两种模式互斥。读取每个标的 data_coverage，实际覆盖不足时缩小结论范围；提供方未标记价格口径时须说明。代码模式共享CLI预算660秒、事件研究300秒，宿主另留退出余量。

传 `datasets`（1..5项 `{symbol,price_basis,bars}`，bars 是按日期升序的 date/open/high/low/close/volume，每组最多2000条）、`strategies`（1..5项 `{name,strategy}`，完整既有DSL的JSON对象）。可选 `train_bars=126,test_bars=63`（各30..1000）、`capital=1000000`。每组至少训练+测试长度。

通过现有 get_kline 取完整数据，读取用户策略后转换为JSON；parameters 引用复用现有引擎解析。候选应事先确定，只在用户要求优化时扩展候选，MUST NOT 看测试窗口收益后反复改参数并仍称样本外。

每个标的独立滚动训练，按训练总收益选候选（并列按输入顺序），在其后的非重叠完整测试窗口评估。返回每个候选的训练结果、选中者及测试结果；全区间 sensitivity 是样本内比较。尾部不足完整测试窗口会报告unused_tail_bars。

选择使用相同初始资金下的实际 `final_equity`，不使用展示精度舍入后的收益。所有入场/退出条件先校验，未触发的条件也不能绕过检查；坏候选单独返回 error，不中断合法候选。无法定义的 `profit_loss_ratio` 为null，不能当作0；其余数值溢出或无效Unicode输入返回JSON错误。

每个窗口从现金和重新初始化的指标开始，不拼成连续组合；MUST NOT 把各窗口年化收益平均当成实际年化。只允许next_open。关注候选错误、交易数和未平仓；收益含未平仓市值，交易统计仅含已平仓。不同标的和不同参数的收益分散程度是稳健性证据，不是自动策略认证。缺少历史股票池、退市样本、公司行为和限价数据时保留原回测限制。

可选扩展参数：`cost_multipliers`（1..6个0..20的成本倍数，默认 `[1.0, 1.5, 2.0]`，自动升序去重）、`benchmark`（仅 `symbols` 模式）或离线 `benchmark_bars`（配合可选 `benchmark_symbol`）。对应输出每个标的的 `cost_sensitivity`（含 `breakeven_multiplier`）、`yearly_breakdown`（按自然年拆解收益、最大回撤与已平仓笔数）、`regime_breakdown`（按 MA20/MA60 与 20 日涨跌幅分 `uptrend`/`sideways`/`downtrend`）、`benchmark_attribution`（超额收益、IR、Beta、年化 Alpha、上/下行捕获率）与 `bias_checks`（样本外年化衰减、小样本交易数、参数切换稳定性、单年收益集中度、费用脆弱性、日期断档、幸存者偏差），顶层附带统一 `data_quality`。

## 快照比较：compare_analysis_snapshots

传 `previous/current` JSON对象；嵌套字典按JSON Pointer输出变化，数组按整体比较。批量股票应先以symbol构造字典，时间戳/采集耗时等机械字段先按需求排除，避免无意义变化。

状态为added/removed/changed/unavailable/recovered。null 或包含error的对象表示不可用；removed只表示键从输入消失，MUST NOT 自动解释为退市、卖出或业务事件。缺少历史输入时仅做当前分析；持久化、调度及通知由宿主负责。

可选传入 `rules`（`[{symbol?, field, op, value, label?}]`）检验用户阈值。输出除原始 `changes` 外，还返回按优先级排序的 `prioritized_changes`、分桶摘要 `digest`（`thesis_changes`、`risks`、`first_triggered`、`evidence_gaps`、`other_changes` 及 `counts`）与统一 `data_quality`。规则仅在上期明确未满足且本期首次满足时计入 `first_triggered`；字段缺失、移除或不可用归入 `evidence_gaps`。

## 组合与量化研究

权重、参与率和收益均用小数，5% 输入 0.05。日期为 YYYY-MM-DD。相似行情与因子研究中，若日线带 adjusted 字段，必须与 price_basis 一致。指数请使用插件已识别的市场代码。价格、成交金额与本金使用同一币种和单位。检查数据时间、市场与来源，跨市场先换汇、统一交易日，缺失不填零。基金披露的 weight_pct 要除以 100。以下命令复用 `python tools/stateless_analysis.py <命令> --input <请求文件>`，文件只含工具参数。

### 单期收益归因 attribute_portfolio_return（attribution）

传 sectors 数组，每行 sector、weight、benchmark_weight、return_local、benchmark_return 和可选 fx_return。使用同一期间的期初权重，两套各合计 1，现金单列。基准行业收益与组合当地收益应采用相同的汇率处理口径，此处只将组合的汇率影响单列。默认汇率变动及 cost_return 为零。费用以正数传入。配置贡献等于行业超配比例乘该行业相对基准整体的超额收益。选择贡献以组合权重计算，含交互项。汇率贡献以当地收益后的价值计算。提供 actual_return 后报告实际净收益减模型结果的 residual。期间有现金流或调仓先分段，禁止直接相加多期贡献。

### 单层持仓穿透 analyze_portfolio_lookthrough（lookthrough）

positions 每项含 symbol、weight，总和为 1。直持不填 holdings，基金必须提供披露日期 as_of 和 holdings 数组，每项 symbol、weight，按基金净值计。可从 get_etf_details 提取披露持仓，不能用指数成分代替。空数组表示全部未知。按来源汇总重叠，披露不完整时保留 undisclosed_weight。不同披露日的合计只能视为估算。嵌套基金停在第一层。

### 盈利预期变化 analyze_earnings_revisions（revisions）

查询市场预期先用 `get_financials(symbol, include_consensus=true)`。按 consensus.estimates 中的 source、period、metric 分列 mean、count、currency、basis 和 as_of。Yahoo 0q/+1q、0y/+1y 为当前/下一财季、当前/下一财年，trend 是同一期间较早的 EPS 预测值。同花顺 FY 年度净利润已换算为元。不要跨来源合并样本或把相对期间直接当作确定的财报期。

A 股按来源分列。米筐 rqdata 提供年度预测，snapshot_date 是交易日，as_of 包含已知入库延迟。unit=provider_native 的金额须先核实数量级。Tushare method=reconstructed 是过去 180 天各机构最新研报的等权均值，须标注重建、样本数和日期，不能冒充历史一致预期快照。只有重建样本时仅报告相对研报样本的偏差，不作为 `kind=consensus`。两者均不得用全年数比较单季业绩。

核对 A 股和美股历史预期时用 `get_financials(symbol, consensus_as_of="YYYY-MM-DD")`，截止日至少早于首次公告一天。仅 consensus 受截止日约束。选匹配的财季或财年，使用行内 as_of，禁止把 fetched_at、截止日或报告期末代作快照日。各指标日期不同时分开比较。adjusted EPS 不可直接与 GAAP EPS 比较。展示 Fiscal.ai 结果须附 [Data provided by Zacks Investment Research, Inc., www.zacksdata.com](https://www.zacksdata.com)。日期不明、历史缺失或口径无法确认时不判断超预期。

财报超预期用 `mode="surprise"`。例：

```json
{
  "mode":"surprise","period":"FY2025Q4","currency":"USD",
  "previous":{"symbol":"AAPL","period":"FY2025Q4","currency":"USD","basis":"GAAP diluted","kind":"consensus","source":"fixture:archive","date":"2025-10-28","eps":2},
  "current":{"symbol":"AAPL","period":"FY2025Q4","currency":"USD","basis":"GAAP diluted","kind":"actual","source":"fixture:release","date":"2025-10-29","eps":2.3}
}
```

两侧传同一组 eps、revenue 或两者。传营收需两侧提供一致的 revenue_unit。日期为预期快照日和首次公告日，精确到日，拒绝同日或事后快照。逐项返回实绩减预期的差额、方向和 surprise_pct（差额除以预期绝对值乘 100，预期为零时百分比为 null）。示例仅为假设。宿主须核实历史一致预期出处、拆股调整及会计口径，工具只校验所传字段。只有报告期、最新预测或事后回填值时，明确缺少公告前快照，不能判断是否超预期。

默认 `mode="revision"`。传同一标的 period、currency 和 previous、current 两份 {date,eps,price}。两份快照可附 symbol，若都提供必须指向同一证券。使用同财年的历史预测快照，核对机构样本和拆股口径，禁止用已实现利润替代预测。先固定旧市盈率更新 EPS，再按新 EPS 更新市盈率，两个 contribution 相加为价格收益。旧 EPS 非正时不算增长率，任一期非正时不拆估值。

### 策略容量 estimate_strategy_capacity（capacity）

传 capital、participation、可选 days（默认 1）和 trades。每行 symbol、delta_weight、turnover。后者为执行前逐日成交金额数组，保留真实零成交日，禁止用换手率或成交股数。单票容量等于日均成交额乘参与率和天数再除以权重变化绝对值，组合取最小值。零流动性对应容量 0，所需天数未知。此为静态估计，未模拟冲击成本与排队。

### 历史相似行情 find_similar_periods（similarity）

传 window、horizon、可选 top（默认 5）。离线传价格数组 prices（每行 date、close）和 price_basis。在线改传 symbol、start_date、end_date。用最新 window 个日收益率作为查询，按均方根距离从小到大选不重叠片段，同距离优先较早片段，后续 horizon 根的收益截止日严格早于查询起点。核对实际 query_end。只比较价格路径，未控制市场环境。样本均值不等于未来期望。

### 横截面因子 evaluate_factor（factor）

传 factor（价格类 `momentum/reversal/volatility` 或基本面类 `value/quality/growth/expectation/return/risk`）、lookback（基本面因子可省略）、horizon、groups。离线传同市场 datasets，每项 symbol、price_basis、bars（每行 date、close），先裁剪到研究区间。在线改传同市场 symbols、start_date、end_date。基本面因子传带 `filed_date` 的 `fundamental_panels`（严格按 `filed_date <= 观察日` 对齐防未来函数；美股在线模式自动使用 SEC 年报首披数据时支持 quality（roe/gross_margin/cash_conversion）、growth（revenue_growth/net_income_growth）、risk（debt_to_equity），其他因子须传面板或明确指定上述指标），可选 `metric`、`direction`、`neutralize_by`（`sector` 需同行业至少 2 只 / `market_cap` 需截面至少 3 只有效标的）及 `subperiods` / `subperiod_mode="yearly"` 做分期对比。每个截面只使用一个指标，默认选有效覆盖最多的候选，同数按候选顺序选。跨分期边界的收益窗口不计入分期结果。保留足够回看和未来样本。两种行情输入互斥。复权口径不明时先核实。

美股自动因子每财年只保留一份首披快照。若首份 10-K 披露了年末负债和权益，但营收和毛利润仅覆盖第四季度，可计算负债权益比，不能计算全年毛利率。后来首次披露的全年指标不回填该财年的因子快照。

查询历史时点财报时调用 `get_financials(symbol, as_of="YYYY-MM-DD")`：美股按 SEC `companyfacts` 实际 `filed <= as_of` 还原当时可见数据并在 `pit.subsequent_revisions` 单列后续修订；A/港股在提供方含 `disclosure_date` 时按披露日过滤（明示无重述历史），无披露日时扣留最新重述与顶层快照并返回 `pit_status="restated_only_unavailable"`，不与 `include_dcf_inputs=true` 混用。

按日期并集每隔 horizon 根观察一次，使用截至当天的区间收益、相反数或日收益总体标准差。历史窗口不完整的股票当期不参与。按得分从低到高分组，并列用平均秩。IC 为因子与后续收益的 Pearson 相关，RankIC 对秩计算。任一入组股票缺少期末价时，该组收益与当期相关性为空。空组或常量导致的未定义项保留 null。报告各期 n、missing_forward、有效期数及覆盖范围。spread 为最高组减最低组，未扣费。注意幸存者偏差、停牌和样本选择，不能直接当成可交易策略。


研究开始前固定历史股票池、方向、回看期、horizon、分组数及训练与样本外日期。分别调用 evaluate_factor，各段独立留足回看和远期区间，确保训练标签不跨入验证段。比较 mean_group_returns 的单调性、group_samples、IC 和 RankIC 的方向与稳定性。各组只对有值的期间等权平均，样本不齐时不能用两个均值相减代替 mean_spread。若只有当下名单或全样本结果，披露局限，不宣称样本外有效。除非用户明确要求，禁止遍历参数挑选最佳结果。只有交易规则可由现有 DSL 完整表达时才用 run_backtest 或 validate_backtest，否则标明可交易性尚未验证。

## 股本、偿债、交易与股息复盘

下面四个参数均为对象，可单独调用，也可与原工具的完整输入合用。结果在同名字段中。只传有依据的数字，明确为零才填 0。日期统一为 YYYY-MM-DD，金额用原币基本单位，数量用股，比例用小数。工具不存储持仓或交易记录。

### 核对股东回报与稀释

向 `analyze_disclosure_changes` 传 `shareholder_return`。从同一期间报表的权益变动表、回购及激励附注核对以下字段，`source` 写明报告期、链接和页码，`currency` 写币种。拆股先统一股数口径。

- 期初、期末已发行股数分别为 `opening_issued`、`closing_issued`，其中库存股为 `opening_treasury`、`closing_treasury`。已发行减库存为流通在外股数。
- `issued` 为不含激励的新增股份，`incentive_new` 为激励增发，`incentive_treasury` 为转给激励对象的库存股。`repurchased` 包括买入后注销的数量，`cancelled` 同时冲减已发行和库存。检查两项 unexplained 差额，再解释净稀释率，不能重复扣减注销。
- `dividends` 和 `buyback_cash` 用实际支付额，计划金额剔除。`common_income` 除以基本每股收益的加权平均股数 `weighted_shares`，对照 `reported_eps`。可补 `diluted_eps`。基本 EPS 非正时不报稀释比例。EPS 差额还要核对四舍五入和利润归属。

### 到期日压力测试

先按[支付时间表](mehrling.md)查证数据。向 `analyze_disclosure_changes` 传 `liquidity`，按币种分开。下例回款延后且融资全部落空时，1 月 15 日缺 80，月底余额仍有 10。

```json
{"liquidity":{"source":"假设示例","currency":"CNY","as_of":"2025-01-01","opening_cash":20,"delay_days":20,"financing_cut":1,"flows":[{"date":"2025-01-10","receipts":90,"due":0,"financing":0},{"date":"2025-01-15","receipts":0,"due":100,"financing":30}]}}
```

只计分析日可用现金。未来各日汇总一次回款、刚性付款和满足提款条件的融资到账额。融资前余额排除所有新增融资。基准、延收、融资削减和联合情景均按日终识别首次及最大缺口。日内收支顺序未知时不能排除临时短缺。

### 买卖决策复盘

向 `attribute_portfolio_return` 传 `decision_review`，含 symbol、entry_date、可选 exit_date 和升序 prices（date、high、low、close）。先用 get_kline 核实价格、复权口径、完整交易日及比较起点。仅适用于单笔多头收盘成交。MFE、MAE 从买入收盘价起算，取下一交易日至卖出日的高低点。卖后表现截至样本末日，未卖或没有卖后样本时为 null。

持有和定投共用样本首日及相同初始预算，现金无息，允许零碎股。定投每隔 dca_interval 个样本交易日等额买入一次，默认每天。fee_rate 默认 0，按买卖成交额计费。未卖部分按末日收盘价计值。vs_hold、vs_dca 为实际收益率减对应基准收益率。多笔加减仓或日内成交不能直接套用。

### 月度股息现金流

向 `attribute_portfolio_return` 传 `dividend_income`，含目标 currency、start_month（YYYY-MM）、months（1 至 120）、monthly_target 和 payments。payments 可传空数组。只计算支付月在窗口内的记录，excluded_payments 返回排除条数。期初股数已包含此前发生的再投资。工具不模拟普通买卖。期间有买入或卖出时，按持股变化分段计算，逐次核对除息时享有分红的股数。同一支付月先汇总各段可支用现金，再计算一次目标缺口。用 get_dividends 后查原公告核实支付日。仅有除息日时，不推定支付月。每标的每除息日一行，先合并同日同口径事件，估算与公告不能重复。

- 每行给 symbol、source、currency、ex_date、payment_date、shares（窗口内除息用固定期初股数，窗口前已除息的记录逐笔填实际享有分红的股数）、per_share（税前原币）、tax_rate、fx（每原币折合目标币）和 status（announced 或 estimated）。税汇、预计金额及日期均需注明假设。
- 传原币 reinvest_price 时，支付日全额税后再投，允许零碎股，仅参与此后除息的分配。同一次调用中，按假设价格再投资新增的股份，其后续股息即使已公告也计入估算。目标缺口按扣除再投资后可支用现金计算。空月仅表示输入没有对应支付记录，不能证明公司不分红。
- 分段调用不会保留再投资记录。若把上一段预计再投的股份并入下一段 shares，且 status 为 announced，工具会把这些股份的股息也计入 announced_net。此时应注明已公告金额包含估算部分，不能把它全部视为已确认收入。若再投资已实际成交，按核实后的持股数填写。
