---
name: watchlist-digest
description: 自选股每日变化追踪。对比上次有效快照，报告新增、移除、信号变化和数据失效。供宿主收盘后调用。
---

# 自选股变化

日常对话先回答「今天值得看什么」。读取宿主提供的上次有效快照和已确认规则，分别按 [投资逻辑复核](../thesis-review/SKILL.md) 验证到期条件，按 [事件日历](../event-agenda/SKILL.md) 核实公告、财报和改期。盘中只读当前行情和已披露事件，不提交收盘基线。用户未指定名单且宿主没有自选时，询问名称或代码。

按判断失效、新增风险、重要事件、用户阈值、普通异动排序。同一标的合并，首屏突出最重要的三件事，额外失效或重大风险也要列明。逐项说明发生了什么、为何影响原判断、来源及当地时间、下一步验证；明确区分事实、推断和未知。交易阶段不同的市场分列。单独统计无重大变化和数据不足的数量，首次或缺历史时只列现状，不宣称新增或解除。未获宿主保存、调度或推送确认时，不承诺自动跟踪。以下状态契约用于宿主任务，普通对话只展示人能读懂的摘要。

宿主提供 run_id、市场当地交易日 as_of、可选 symbols、上次 state 和阈值。例 `{"run_id":"A-2026-03-03","as_of":"2026-03-03","symbols":["600519"]}`。同一 run_id 已提交则复用原结果。调度、保存和推送由宿主负责。

1. 未传名单才调用 get_watchlist。读取失败、意外清空或非交易日时保留原状态并说明。按市场分开维护状态，用 check_trading_day（A 股传 CN）和 get_trading_phase 确认交易日已收盘。拒绝用早于已提交日期的快照覆盖基线。休市市场保留原状态，按市场和代码去重，将代码拼成逗号分隔的 symbols 字符串调用 run_watchlist_analysis，逐项核对 results 和行情实际日期。仅用截至 as_of 已有的信息，历史回放需要对应历史快照。
2. 以规范代码为键，提取收盘价、趋势信号、资金方向和风险项，固定单位，风险项按标识排序。缺失或过期字段设 null，保留上次有效值及日期另存于 last_good。采集时间和来源单独放 evidence。首次运行只建基线。
3. 用 compare_analysis_snapshots(previous=state.snapshot,current=本期快照)。只对确实退出名单的标的报告移除。区分 unavailable 和 recovered，与上次有效数据比较时注明跨度。优先报风险新增、方向反转、用户阈值跨越，普通价格变化汇总。全量失败不推进基线。
4. 返回 JSON `{run_id,as_of,status,changes:[{symbol,field,before,after,status}],evidence,warnings,next_state:{as_of,snapshot,last_good}}`。status 为 ok、partial 或 blocked。禁止把失效解释为信号解除。blocked 时 next_state 为原状态。宿主核对上一版状态后按 run_id 原子保存成功结果并去重通知，版本冲突时重新读取。
