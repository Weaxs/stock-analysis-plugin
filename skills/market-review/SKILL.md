---
name: market-review
description: 多市场大盘复盘：分析指数、市场宽度、板块、消息、温度和次日策略。用于市场级研判；个股分析用 stock-analysis。
---

# 大盘复盘分析

## 输入数据说明

先运行：

```bash
python3 scripts/gather.py [A|HK|US]
```

gather 工具返回以下字段：
- `indices` — 主要指数表现（涨跌幅、成交量）
- `stats` — 涨跌家数、涨停/跌停统计（仅 A 股）
- `sectors` — 领涨/领跌板块排名（仅 A 股）
- `news` — 当日市场相关新闻
- `regime` — 市场阶段判定（trending_up/down, sideways, volatile, mixed）
- `temperature` — 市场温度分数与信号灯
- `strategy_stance` — 建议策略姿态（offensive/balanced/defensive）

## 分析框架（7 个板块）

### 1. 盘面总览
- 各指数涨跌幅一览
- 涨跌家数、涨停/跌停数量
- 市场温度分数与信号灯判定
- 成交额变化（放量/缩量）

### 2. 指数结构
- 大盘 vs 中小盘表现差异
- 权重股与题材股分化程度
- 指数位置（突破/回落/震荡区间）

### 3. 板块主线
- 领涨板块及其逻辑（政策/业绩/事件）
- 领跌板块及其原因
- 主线持续性判断（首日/加速/退潮）

### 4. 资金与情绪
- 成交额水平（历史分位）
- 涨停/跌停比作为情绪温度计
- 连板高度与赚钱效应

- A 股和港股复盘分别调用 `get_macro_anchors(group="liquidity_a"|"liquidity_hk", days=30)`，与成交额、行业表现和消息数据并行获取。按[宏观流动性分析口径](../stock-analysis/references/macro-liquidity.md)填入报告的 `macro_liquidity`。历史日期复盘只采用分析时点已可获得的数据。

### 5. 消息催化
- 当日重要政策/新闻
- 对市场的影响路径
- 后续可能的演绎方向

### 6. 明日策略
根据信号灯给出建议：
- 🟢 绿灯（>=60）：进攻策略，可适当加仓，关注领涨板块
- 🟡 黄灯（40-59）：均衡策略，控制仓位，精选个股
- 🔴 红灯（<40）：防守策略，降低仓位，回避高位股

### 7. 风险提示
- 需要注意的系统性风险
- 信用风险偏好：可调用 `get_cds_index`（A 股用 `source="cn", tenor="1Y"`，index 取 `"高等级"` 和 `"民企"`，美股用 `source="global", index="CDX.NA.IG"` 和 `"CDX.NA.HY"`），报告指数、期限、窗口变化与分位；信用利差走阔是风险背景，不是择时信号
- 板块/个股层面的风险信号
- 外围市场可能的影响

## 输出

按 [市场复盘 schema](../../schemas/market_review_schema.json) 构建报告对象，再调用 `render_market_report`。缺失的市场数据保持为空并在 `risks` 中说明，不用定性文字补齐。报告文件/连接器交付或分工研究时，必须读取[宿主研究与报告交付](../stock-analysis/references/host-workflows.md)；本轮仅剩回复时才传 `final=true`，否则保持默认 false。

## 多市场支持

- A 股：完整 7 板块分析
- 港股/美股：因数据限制，聚焦指数结构 + 消息催化 + 策略建议

完成标准：市场阶段、温度和次日策略均可追溯到返回数据，非 A 股报告不出现 A 股专属宽度或板块结论。

数据不足时 temperature.score 和 strategy_stance 保持 null，temperature.level/signal 为 unknown。将 data_quality.limitations 保留在报告中；未知状态不能写成中性、均衡或有效仓位建议。

## 历史信号复盘（可选）

当用户进行收盘复盘且本机存在历史信号记录时，可按需调用 `evaluate_signals` 检查是否有到期未结算的分析信号；仅在存在新结算记录时，保持 `render_market_report` 的 `final=false`，并在渲染结果末尾显式追加基于本次返回已结算条目（`outcome` 为 `target_hit`、`stop_hit`、`timeout_profit`、`timeout_loss` 或 `timeout_flat`）汇总的简短胜率与平均收益摘要后再交付（不混用 `get_signal_summary` 的历史累计值）；无记录或未到期时直接跳过，不干扰大盘复盘主流程。
