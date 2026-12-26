---
name: thesis-review
description: 投资逻辑跟踪与证伪。按预先记录的指标、期限和失效条件，结合财报及公告逐条复核。
---

# 投资逻辑复核

对话中先用用户原话重述关注理由，读取宿主已有规则。初次建档或更改规则时给出「判断、可观察指标、比较口径、验证时间、失效条件」草案，区分用户指定与助手建议。只追问会改变判定的缺项，用户确认前不写入、不安排提醒。没有历史记录时明确说明，不能假定旧判断。宿主无记忆时给出可复制的规则和本期基线，不能声称已保存或会主动提醒。

复核时先说判断增强、维持、弱化、失效或待验证，再逐条列出上次值 → 本次值、报告期、证据出处、最强反证和下次验证条件。用户若只要求复核，不改写原规则。以下 JSON 用于宿主工作流或用户指定的结构化输出。

宿主按财报或公告触发，提供 run_id、symbol、as_of、state 和首次建档的 rules。例如 `{"id":"growth","metric":"营收同比","unit":"%","op":">=","threshold":20,"period":"latest_quarter","kind":"support"}`。period 可填固定期（如 2026Q1）或 latest_quarter。后者逐季滚动到 as_of 已正式披露的最新报告期，实际期间写入 checks，正常换季不改变规则版本。每条必须有来源口径，区分单季、累计、同比基期和币种。kind 为 support 或 invalidate。未给出阈值时返回待确认草案，不擅自建档。

1. 读取上次已确认的规则版本。只在明确要求修订时另建版本，保留原规则和历次判断。相同 run_id 复用已有结果。
2. 调用 get_financials、get_announcements，必要时用 extract_article 核对原文、analyze_disclosure_changes 对照新旧披露。同财年的两份一致预期可用 analyze_earnings_revisions。比较公告前一致预期和实绩时按[财报预期差说明](../stock-analysis/references/stateless-analysis.md)使用 `mode=surprise`。仅使用披露时间不晚于 as_of 的证据。不能用财报期末日代替披露日期。
3. 按规则逐条比较原始值与阈值。缺失、过期、口径不符或证据冲突记 unknown。确认触发 invalidate 才判失效。其余有 unknown 时待验证，否则按支持条件满足数相对上次增加、持平、减少判增强、维持、弱化。首次或换版本只建基线，已触发的失效条件仍须报告。同一报告期同一证据不重复判定变化。与最近一次完整、同口径、同版本检查比较，待验证时保留上次完整基线。列出反证，next_check_date 取已确认的下次披露日期或宿主指定复核日，未知填 null。
4. 返回 JSON `{run_id,symbol,as_of,verdict,next_check_date,checks:[{id,value,unit,period,result,source,published_at}],warnings,next_state:{version,rules,last_checks}}`。采集失败保留历史有效检查。宿主按版本和 run_id 去重保存及通知，不自动交易。

## 管理层承诺兑现核查

用户要求核查管理层指引、产能/投产时间表、利润率目标或回购/分红承诺是否兑现时，按以下字段逐项列示，不以二手转述代替原文：

| 承诺事项 | 承诺原话摘要 | 承诺日期与出处 | 原定期限 | 口径与目标值 | 实际兑现值与披露日 | 状态（兑现/未兑现/延期/下修/变更口径/待到期） | 延期或变更说明 |
| --- | --- | --- | --- | --- | --- | --- | --- |

- 用 `get_announcements` + `extract_article` 提取原始公告/年报/电话会表述，跨期表述变化可用 `analyze_disclosure_changes` 定位行号差异。
- 严格核对时间先后：只以不晚于 `as_of` 的正式披露判定兑现情况；未到原定期限且无提前变更公告的标为「待到期」。
- 若管理层变更统计口径（如剔除项目、调整基期或改用非 GAAP 口径）使表面达标，必须单列「变更口径」并说明可比性差异；缺少原文或实际值时明示缺口，不推定兑现。
