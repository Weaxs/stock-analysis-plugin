---
name: event-agenda
description: 自选股事件日历与提醒。汇总未来财报、董事会、除息及公告明确的解禁日期，追踪改期和取消。
---

# 事件日历

宿主提供 run_id、当地起始日 as_of、可选 days（默认 7 个自然日，含当天）、symbols 和 state。例 `{"run_id":"hk-1","as_of":"2026-03-02","symbols":["00700.HK"],"days":7}`。

1. 未传名单时用 get_watchlist。按市场调用 get_market_capabilities 确认覆盖。用 get_earnings_calendar 查询相关报告期，get_dividends 的 calendar 模式查询除息日。用 get_announcements 和 extract_article 核对已披露的解禁、改期和取消。公告查询截至 as_of，取正文中的事件日期。无专门解禁源时注明覆盖有限。
2. 先核实上次已提醒的事件，再按日期过滤。events 只展示当地日期位于窗口内的有效事件，附时区、来源和发布时间。区分董事会、预计披露、正式披露、除息和派息，provider_only 标为预计。缺日期列入待确认，禁止补猜。
3. 用市场、代码、类型、报告期或公司行动标识作稳定键，与上次 state.events 比较。按披露顺序记录变化，日期变化标 rescheduled，明确取消才标 cancelled。跨出窗口的改期和取消也要单列在 changes，通知宿主撤回旧提醒。例如 3 月 5 日改到 20 日，即使 20 日尚未进入窗口也要报告。数据缺失不能撤销提醒，移出窗口与取消分开。按时间排序。
4. 返回 JSON `{run_id,events:[{key,symbol,type,date,timezone,certainty,source,published_at,change}],changes:[{key,change,old_date,new_date,published_at,source}],warnings,next_state:{events}}`。取消时 new_date 为空。next_state.events 保留待核实、已改期及已取消的最新状态，重复披露不重复报变更。宿主按 run_id 幂等保存，按 key、变更类型、前后日期、确认状态和披露时间去重推送，已提交的运行直接重放。
