---
name: paper-trading
description: 模拟盘与逐笔交易日志。仅做纸面撮合，核对历史信号、现金、可卖数量、费用和净值，交由宿主保存。
---

# 模拟交易日结

只处理模拟账户，严禁连接券商、发单或修改真实持仓。宿主输入 run_id、交易日 as_of、单币种账户 state（cash、positions、ledger、last_date）、待处理 orders 和费用、滑点、整手、结算规则。订单例 `{"id":"a1","symbol":"600519","side":"buy","quantity":100,"signal_date":"2026-03-02","reason":"测试"}`。缺少账户或执行规则时返回 blocked，不自行设定本金。已提交 run_id 重放结果。先按订单 id 核对本批及历史流水，内容相同只处理一次，内容冲突则整批 blocked。已明确拒绝的订单同样不得重试。

1. 允许宿主提供带来源的未复权日线。用 get_trading_days（A 股传 CN，排除 assumed_trading_days）核实信号之后首个交易日，get_kline 核对交易日、成交量及复权口径。仅当明确未复权时才取其开盘价和收盘价，否则使用宿主提供的未复权行情。只处理已结束的交易日。无可靠日历、价格口径、交易状态、涨跌停限制或发生未处理公司行动时暂停相关核算。跳日时从 last_date 后首个交易日逐日补齐，按实际交易日更新可卖量。已过账日收到迟到订单时暂停并提示宿主对账，未来订单保留待处理，禁止使用信号当日收盘价成交。
2. 仅模拟次日开盘市价单，按预先约定顺序。买入价为开盘价乘 (1+滑点率)，卖出乘 (1−滑点率)。核对整手、价格限制、可卖数量和现金，停牌、零成交、封板或余额不足记录未成交及原因，禁止透支和裸卖。缺数据与明确未成交分开。
3. 用宿主确定性计算器按币种精度逐笔结算。买入扣金额与费用，卖出加金额减费用，按结算规则更新可卖量。按收盘价计算净值并复核现金流水与持仓数量。例：现金 2000，买入 100 股，成交价 10，费用 5，收盘价 11，则现金 995，净值 2095。无计算器、核对失败或数据不全时整批回滚，返回原 state 和待核验项。
4. 每笔 ledger 含 id、symbol、signal_date、execution_date（实际撮合日）、side、quantity、price、fees、带符号的 cash_delta 和 quantity_delta、成交后现金和可卖量、状态、原因和数据来源。拒单也记账，两个增量均为零。阻塞回滚时 fills、rejected 置空，nav 为 null，不推进 last_date。
5. 返回 JSON `{run_id,status,as_of,fills:[{id,symbol,signal_date,execution_date,side,quantity,price,fees,cash_delta,quantity_delta,reason,source}],rejected,pending,nav,warnings,next_state:{cash,positions,ledger,last_date}}`。流水保留信号、订单和成交关联。宿主按账户版本与 run_id 原子写入并发送摘要。注明日线模拟未覆盖排队和部分成交。
