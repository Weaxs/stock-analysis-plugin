# 宏观流动性与估值敏感性

| 市场 | 调用 | 分别核对 |
|---|---|---|
| A 股 | `get_macro_anchors(group="liquidity_a", days=30)` | 国债收益率、FR007/FDR007 和 LPR 反映不同融资环节，M1 同比与社融增量补充信用背景。可另用贴近标的和期限的 `get_cds_index` 核对信用条件。用消费、订单、利润与盈利预期检验增长端。 |
| 港股 | `get_macro_anchors(group="liquidity_hk", days=30)` | 美债名义和实际利率、DXY、USD/CNH、USD/HKD、HIBOR 和南向净成交。联系汇率机制传递美元利率环境，本地资金松紧用 HIBOR 核对。南向总额仅描述全市场，行业流向需同口径行业证据。 [香港金管局联系汇率机制](https://www.hkma.gov.hk/eng/key-functions/money/linked-exchange-rate-system/how-does-the-lers-work) |

- 保留工具 `anchors` 中每项实际 `as_of/source/unit/window_start/window_change` 与 `missing`，形成报告的 `macro_liquidity`。说明 `meta.warnings`、滞后和单观察值窗口。日频 `days` 为观测数上限，月频用相近长度的月度窗口。货币与社融观测月是统计期间，披露日需另外取证。利率绝对变化按百分点解读，1 个百分点为 100 bp。
- FR007/FDR007 是上午定盘价，作为 R007/DR007 所代表资金面的代理。M1 自 2025 年 1 月启用新统计口径。月度社融增量有季节性，结合同比和分项判断，滞后月份不能填作当期值。 [中国外汇交易中心定盘口径](https://www.chinamoney.com.cn/english/bmkfrr/) · [人民银行 M1 口径公告](https://www.pbc.gov.cn/chubanwu/fileDir/resource/cms/2025/06/2025062416082199683.pdf#page=9)
- `valuation` 写可由数据支持的折现率、融资成本和风险偏好传导。长久期创新药和生物科技更依赖远期现金流与融资条件。 `fundamentals` 独立报告政策、支付环境、临床进展、License-out、现金消耗、融资与盈利兑现。A 股国债利率下行时核对信用和盈利，用需求证据区分流动性宽松与增长预期走弱。每条因果解释保留待验证条件。宏观数据不生成独立买卖信号。

## 历史方向核验

先确定窗口，再取同一地区市场指数与利率的实际观察日。用时点可得的宏观数据，短窗对齐美股收盘与港股下一交易日。并列指数原始收益、同期大盘或行业基准和独立事件；估值分析需要同口径估值序列。可用 `analyze_event_study` 计算预先定义的公告事件前后超额收益。

以下以自然年末为检查窗口。利率为 FRED DFII10 每年最后一个有数据的观察，起点为 2021-12-31 的 −1.04%。指数收益为恒生指数公司公布的 HSBIO 年度价格表现。 [FRED DFII10 观测表](https://fred.stlouisfed.org/series/DFII10/tables) · [恒生生物科技指数年度表现，图 1](https://www.hsi.com.hk/content/dam/wpb/hsil/en_hk/index_flash/content/20260318T000000.pdf#page=1)

| 区间 | 美债 10Y 实际利率期末观察 | 利率变化 | HSBIO |
|---|---|---:|---:|
| 2022 | 2022-12-30 · 1.58% | +262 bp | −18.7% |
| 2023 | 2023-12-29 · 1.72% | +14 bp | −24.0% |
| 2024 | 2024-12-31 · 2.24% | +52 bp | −15.7% |
| 2025 | 2025-12-31 · 1.93% | −31 bp | +64.5% |

年度方向与折现率假设相容，幅度没有单调关系。2023 年仅有 14 bp 的期末利率变化，指数跌幅仍比 2022 年更大。2025 年需同时核对临床和对外授权驱动。四个年度窗口只能核对方向，未控制成分调整、政策、基准和估值口径，也不能推断利率的独立贡献。

月度反例为 2026 年 9 月。DFII10 从 8 月 31 日的 2.44% 升到 9 月 30 日的 2.93%，同期 HSBIO 上涨 7.3%。利率方向无法解释该月表现，应再查港股本地资金、板块基准和独立行业事件。 [FRED DFII10 观测表](https://fred.stlouisfed.org/series/DFII10/tables) · [恒生指数公司 2026 年 9 月回顾](https://www.hsi.com.hk/content/dam/wpb/hsil/zh_hk/monthly_roundup/content/20261005T000000.pdf#page=1)
